"""Per-key token quota and requests-per-minute enforcement (in-process)."""

from __future__ import annotations

import asyncio
import time
from collections import deque

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from electric_castle_gw.auth.keys import Principal
from electric_castle_gw.db.models import UsageRecord
from electric_castle_gw.errors import GatewayError


async def tokens_used(session: AsyncSession, key_id: int) -> int:
    total = func.coalesce(func.sum(UsageRecord.input_tokens + UsageRecord.output_tokens), 0)
    used = (
        await session.execute(select(total).where(UsageRecord.api_key_id == key_id))
    ).scalar_one()
    return int(used)


class TokenLedger:
    """Lifetime token totals per key: lazily loaded from the DB, then kept current in memory."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._totals: dict[int, int] = {}
        self._lock = asyncio.Lock()

    async def total(self, key_id: int) -> int:
        if key_id not in self._totals:
            async with self._lock:
                if key_id not in self._totals:
                    async with self._sessions() as s:
                        self._totals[key_id] = await tokens_used(s, key_id)
        return self._totals[key_id]

    def add(self, key_id: int, tokens: int) -> None:
        if key_id in self._totals:
            self._totals[key_id] += tokens


class RateLimiter:
    def __init__(self) -> None:
        self._windows: dict[int, deque[float]] = {}

    def check(self, key_id: int, rpm: int) -> None:
        now = time.monotonic()
        window = self._windows.setdefault(key_id, deque())
        while window and window[0] <= now - 60:
            window.popleft()
        if len(window) >= rpm:
            retry = max(1, int(60 - (now - window[0])))
            raise GatewayError(
                429,
                f"Rate limit of {rpm} requests/minute exceeded",
                "rate_limit_error",
                "rate_limit_exceeded",
                headers={"retry-after": str(retry)},
            )
        window.append(now)


class Limits:
    def __init__(self, ledger: TokenLedger) -> None:
        self.ledger = ledger
        self.rate_limiter = RateLimiter()

    async def enforce(self, principal: Principal) -> int | None:
        """Raise 429 if the key is over its limits. Returns remaining quota (None = unlimited)."""
        if principal.rpm_limit:
            self.rate_limiter.check(principal.key_id, principal.rpm_limit)
        if principal.token_quota is None:
            return None
        remaining = principal.token_quota - await self.ledger.total(principal.key_id)
        if remaining <= 0:
            raise GatewayError(
                429,
                "Token quota exhausted for this API key",
                "insufficient_quota",
                "insufficient_quota",
            )
        return remaining
