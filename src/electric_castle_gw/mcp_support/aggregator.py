"""The gateway's own MCP endpoint (/mcp, Streamable HTTP).

Aggregates every upstream MCP server the caller's API key is granted, exposing their tools as
`<label>__<tool>` and proxying calls. Authentication reuses the gateway's API keys."""

from __future__ import annotations

import json
from typing import Any

import mcp.types as mt
import structlog
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import (
    StreamableHTTPASGIApp,
    StreamableHTTPSessionManager,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import Receive, Scope, Send

from electric_castle_gw import __version__
from electric_castle_gw.auth.keys import Authenticator, Principal, extract_key
from electric_castle_gw.db.models import McpServer
from electric_castle_gw.errors import GatewayError
from electric_castle_gw.mcp_support.client_manager import TOOL_SEP, McpClientManager, namespaced

log = structlog.get_logger(__name__)
STATE_KEY = "ecg_principal"


def _principal(ctx: Any) -> Principal:
    request = getattr(ctx, "request", None)
    state = getattr(request, "state", None)
    principal = getattr(state, STATE_KEY, None)
    if not isinstance(principal, Principal):
        raise PermissionError("unauthenticated")
    return principal


def build_mcp_server(
    manager: McpClientManager, sessions: async_sessionmaker[AsyncSession]
) -> Server[Any]:
    async def granted_servers(principal: Principal) -> list[McpServer]:
        if not principal.mcp_grants:
            return []
        async with sessions() as s:
            rows = await s.execute(
                select(McpServer).where(
                    McpServer.id.in_(list(principal.mcp_grants)), McpServer.enabled
                )
            )
            return list(rows.scalars())

    async def on_list_tools(ctx: Any, params: Any) -> mt.ListToolsResult:
        principal = _principal(ctx)
        tools: list[mt.Tool] = []
        for server in await granted_servers(principal):
            try:
                upstream = await manager.list_tools(server)
            except GatewayError as e:
                log.warning("mcp_server_skipped", server=server.label, error=e.message)
                continue
            for t in upstream:
                if principal.can_use_mcp_tool(server.id, t.name):
                    desc = f"[{server.label}] {t.description or ''}".strip()
                    name = namespaced(server.label, t.name)
                    tools.append(t.model_copy(update={"name": name, "description": desc}))
        return mt.ListToolsResult(tools=tools)

    async def on_call_tool(ctx: Any, params: mt.CallToolRequestParams) -> mt.CallToolResult:
        principal = _principal(ctx)
        label, sep, tool = params.name.partition(TOOL_SEP)
        server = next((s for s in await granted_servers(principal) if s.label == label), None)
        if not sep or server is None or not principal.can_use_mcp_tool(server.id, tool):
            text = f"Unknown or forbidden tool: {params.name}"
            return mt.CallToolResult(
                content=[mt.TextContent(type="text", text=text)], is_error=True
            )
        try:
            return await manager.call_tool(server, tool, dict(params.arguments or {}))
        except Exception as e:
            log.warning("mcp_proxy_call_failed", tool=params.name, error=str(e))
            text = f"Upstream MCP error: {e}"
            return mt.CallToolResult(
                content=[mt.TextContent(type="text", text=text)], is_error=True
            )

    return Server(
        "electric-castle-gateway",
        version=__version__,
        instructions=(
            "Aggregated tools from MCP servers granted to your API key. "
            "Tool names are <server>__<tool>."
        ),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


class McpEndpoint:
    """ASGI app: API-key auth in front of the SDK's Streamable HTTP transport."""

    def __init__(
        self,
        manager: McpClientManager,
        authenticator: Authenticator,
        sessions: async_sessionmaker[AsyncSession],
    ) -> None:
        self.authenticator = authenticator
        self.server = build_mcp_server(manager, sessions)
        # Stateless + JSON responses: no sticky sessions needed, works behind any load balancer.
        self.session_manager = StreamableHTTPSessionManager(
            app=self.server, stateless=True, json_response=True
        )
        self._app = StreamableHTTPASGIApp(self.session_manager)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        try:
            principal = await self.authenticator.authenticate(extract_key(headers))
        except GatewayError as e:
            await send(
                {
                    "type": "http.response.start",
                    "status": e.status_code,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b"Bearer"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": json.dumps(e.body()).encode()})
            return
        scope.setdefault("state", {})[STATE_KEY] = principal
        await self._app(scope, receive, send)
