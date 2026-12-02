"""API key generation, verification and the request authentication dependency."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from fastapi import Depends, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from electric_castle_gw.db.models import ApiKey
from electric_castle_gw.errors import unauthorized

if TYPE_CHECKING:
    from electric_castle_gw.runtime import Runtime

KEY_PREFIX = "ecg_"
PREFIX_LEN = 12  # "ecg_" + 8 chars, stored for lookup/display


def generate_key() -> tuple[str, str, str]:
    """Return (plaintext, prefix, sha256 hash)."""
    plaintext = KEY_PREFIX + secrets.token_urlsafe(32)
    return plaintext, plaintext[:PREFIX_LEN], hash_key(plaintext)


def hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


@dataclass(frozen=True)
class Principal:
    """Immutable snapshot of an authenticated API key and its grants."""

    key_id: int
    name: str
    allow_all_models: bool
    model_ids: frozenset[int]
    # mcp_server_id -> allowed tool names (None = all tools on that server)
    mcp_grants: dict[int, frozenset[str] | None] = field(default_factory=dict)
    token_quota: int | None = None
    rpm_limit: int | None = None

    def can_use_model(self, model_id: int) -> bool:
        return self.allow_all_models or model_id in self.model_ids

    def can_use_mcp_server(self, server_id: int) -> bool:
        return server_id in self.mcp_grants

    def can_use_mcp_tool(self, server_id: int, tool: str) -> bool:
        if server_id not in self.mcp_grants:
            return False
        allowed = self.mcp_grants[server_id]
        return allowed is None or tool in allowed


def principal_from_row(row: ApiKey) -> Principal:
    return Principal(
        key_id=row.id,
        name=row.name,
        allow_all_models=row.allow_all_models,
        model_ids=frozenset(g.model_id for g in row.model_grants),
        mcp_grants={
            g.mcp_server_id: (frozenset(g.allowed_tools) if g.allowed_tools is not None else None)
            for g in row.mcp_grants
        },
        token_quota=row.token_quota,
        rpm_limit=row.rpm_limit,
    )


def extract_key(headers: Mapping[str, str]) -> str | None:
    auth = headers.get("authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return headers.get("x-api-key")


class Authenticator:
    """Verifies API keys against the database, with a short-lived in-process cache."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], cache_ttl_s: float) -> None:
        self._sessions = sessions
        self._ttl = cache_ttl_s
        self._cache: dict[str, tuple[float, Principal]] = {}

    def invalidate(self) -> None:
        """Drop cached principals (call after grants or keys change)."""
        self._cache.clear()

    async def authenticate(self, plaintext: str | None) -> Principal:
        if not plaintext or not plaintext.startswith(KEY_PREFIX):
            raise unauthorized()
        digest = hash_key(plaintext)
        hit = self._cache.get(digest)
        if hit and hit[0] > time.monotonic():
            return hit[1]

        async with self._sessions() as session:
            row = (
                await session.execute(select(ApiKey).where(ApiKey.prefix == plaintext[:PREFIX_LEN]))
            ).scalar_one_or_none()
            if row is None or not hmac.compare_digest(row.key_hash, digest):
                raise unauthorized()
            if not row.enabled:
                raise unauthorized("API key has been revoked")
            if row.expires_at is not None and row.expires_at <= datetime.now(UTC):
                raise unauthorized("API key has expired")
            principal = principal_from_row(row)
        if self._ttl > 0:
            self._cache[digest] = (time.monotonic() + self._ttl, principal)
        return principal


# Declared for the OpenAPI spec (Swagger "Authorize" button); the actual parsing is extract_key().
api_key_bearer = HTTPBearer(
    scheme_name="ApiKey",
    bearerFormat="ecg_...",
    auto_error=False,
    description="Gateway API key, sent as `Authorization: Bearer ecg_...`.",
)
api_key_header = APIKeyHeader(
    name="x-api-key",
    scheme_name="ApiKeyHeader",
    auto_error=False,
    description="Alternative to the bearer header: `x-api-key: ecg_...`.",
)


async def require_api_key(
    request: Request,
    _bearer: HTTPAuthorizationCredentials | None = Depends(api_key_bearer),
    _header: str | None = Depends(api_key_header),
) -> Principal:
    """FastAPI dependency: authenticate the caller by API key."""
    runtime = cast("Runtime", request.app.state.runtime)
    principal = await runtime.authenticator.authenticate(extract_key(request.headers))
    request.state.principal = principal
    return principal
