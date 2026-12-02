"""Resources shared by the public and admin listeners of one gateway process."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.auth.keys import Authenticator
from electric_castle_gw.backends.base import BackendAdapter
from electric_castle_gw.backends.openai_compat import OpenAICompatAdapter
from electric_castle_gw.config import Settings
from electric_castle_gw.crypto import Cipher
from electric_castle_gw.db import migrate
from electric_castle_gw.db.engine import create_engine, create_session_factory
from electric_castle_gw.mcp_support.aggregator import McpEndpoint
from electric_castle_gw.mcp_support.client_manager import McpClientManager
from electric_castle_gw.routing.router import ModelRouter
from electric_castle_gw.usage.quota import Limits, TokenLedger
from electric_castle_gw.usage.recorder import UsageRecorder

log = structlog.get_logger(__name__)


class SchemaOutdatedError(RuntimeError):
    """The database schema is not at the head revision and auto-migration is disabled."""


class Runtime:
    """Owns the database engine, upstream HTTP client, caches and MCP machinery.

    Enter ``started()`` once; both ASGI apps read this object from ``app.state.runtime``.
    """

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self.engine = create_engine(settings.database_url)
        self.sessions = create_session_factory(self.engine)
        self.cipher = Cipher.from_settings(settings)
        self.authenticator = Authenticator(self.sessions, settings.auth.cache_ttl_s)
        self.ledger = TokenLedger(self.sessions)
        self.limits = Limits(self.ledger)
        self.recorder = UsageRecorder(self.sessions, self.ledger)
        self.mcp_manager = McpClientManager(self.cipher, settings.mcp.tool_cache_ttl_s)
        self.mcp_endpoint = McpEndpoint(self.mcp_manager, self.authenticator, self.sessions)
        self.adapters: dict[str, BackendAdapter] = {}
        self.model_router = ModelRouter(self.adapters)
        self._external_client = http_client

    async def prepare_database(self) -> None:
        url = self.settings.database_url
        if self.settings.database.auto_migrate:
            await asyncio.to_thread(migrate.upgrade, url)
            return
        current, head = await migrate.current_revision(url), migrate.head_revision()
        if current != head:
            raise SchemaOutdatedError(
                f"database schema is at {current or '<none>'}, expected {head}; "
                "run `electric-castle-gw db upgrade`"
            )

    @asynccontextmanager
    async def started(self, *, serve_mcp: bool = True) -> AsyncIterator[Runtime]:
        """Migrate, open upstream connections and (for servers) run the /mcp session manager."""
        await self.prepare_database()
        client = self._external_client or httpx.AsyncClient(
            limits=httpx.Limits(max_connections=200)
        )
        self.adapters["openai_compat"] = OpenAICompatAdapter(
            client, self.cipher, self.settings.upstream.timeout_s
        )
        try:
            if serve_mcp:
                async with self.mcp_endpoint.session_manager.run():
                    yield self
            else:
                yield self
        finally:
            if self._external_client is None:
                await client.aclose()
            await self.engine.dispose()

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.sessions() as s:
            yield s
