"""Connects to upstream MCP servers on behalf of the gateway.

Each operation opens a short-lived connection (the MCP SDK's transports use anyio task groups that
must be closed by the task that opened them, which makes long-lived pooled sessions fragile inside
a web server). Tool listings are cached per server to keep the per-request cost low."""

import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import mcp.types as mt
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from electric_castle_gw.crypto import Cipher
from electric_castle_gw.db.models import McpServer
from electric_castle_gw.errors import GatewayError

TOOL_SEP = "__"


def namespaced(label: str, tool: str) -> str:
    return f"{label}{TOOL_SEP}{tool}"


class McpClientManager:
    def __init__(self, cipher: Cipher, tool_cache_ttl_s: float) -> None:
        self._cipher = cipher
        self._ttl = tool_cache_ttl_s
        self._tool_cache: dict[int, tuple[float, list[mt.Tool]]] = {}
        # url -> in-process server object (Server / MCPServer). Lets tests and embedded tools
        # register servers without a network hop, e.g. url "inproc://calc".
        self.inprocess: dict[str, Any] = {}

    @asynccontextmanager
    async def connect(self, server: McpServer) -> AsyncIterator[Client]:
        if server.url in self.inprocess:
            async with Client(self.inprocess[server.url], cache=None) as client:
                yield client
            return
        headers = self._cipher.decrypt_headers(server.headers_enc)
        async with (
            create_mcp_http_client(headers=headers) as http,
            Client(streamable_http_client(server.url, http_client=http), cache=None) as client,
        ):
            yield client

    async def list_tools(self, server: McpServer) -> list[mt.Tool]:
        hit = self._tool_cache.get(server.id)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        try:
            tools: list[mt.Tool] = []
            async with self.connect(server) as client:
                cursor = None
                while True:
                    page = await client.list_tools(cursor=cursor)
                    tools.extend(page.tools)
                    cursor = page.next_cursor
                    if not cursor:
                        break
        except GatewayError:
            raise
        except Exception as e:
            raise GatewayError(
                502,
                f"Failed to list tools from MCP server '{server.label}': {e}",
                "upstream_error",
                "mcp_error",
            ) from e
        self._tool_cache[server.id] = (time.monotonic() + self._ttl, tools)
        return tools

    async def call_tool(
        self, server: McpServer, name: str, arguments: dict[str, Any]
    ) -> mt.CallToolResult:
        async with self.connect(server) as client:
            result: mt.CallToolResult = await client.call_tool(name, arguments)
            return result

    def invalidate(self, server_id: int | None = None) -> None:
        if server_id is None:
            self._tool_cache.clear()
        else:
            self._tool_cache.pop(server_id, None)


def result_to_text(result: mt.CallToolResult) -> str:
    """Flatten an MCP tool result into text suitable for a model's tool message."""
    parts: list[str] = []
    for block in result.content:
        if isinstance(block, mt.TextContent):
            parts.append(block.text)
        else:
            parts.append(
                json.dumps(block.model_dump(mode="json", by_alias=True, exclude_none=True))
            )
    if not parts and result.structured_content is not None:
        parts.append(json.dumps(result.structured_content))
    return "\n".join(parts)


def tool_to_openai(label: str, tool: mt.Tool) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": namespaced(label, tool.name),
            "description": tool.description or "",
            "parameters": tool.input_schema or {"type": "object", "properties": {}},
        },
    }


def tool_listing(tool: mt.Tool) -> dict[str, Any]:
    """Shape used in the Responses API `mcp_list_tools` output item."""
    return {
        "name": tool.name,
        "description": tool.description,
        "input_schema": tool.input_schema,
        "annotations": tool.annotations.model_dump(mode="json", exclude_none=True)
        if tool.annotations
        else None,
    }
