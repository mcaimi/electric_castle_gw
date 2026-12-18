from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from electric_castle_gw.db.models import UsageRecord
from electric_castle_gw.usage.quota import TokenLedger

log = structlog.get_logger(__name__)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    estimated: bool = False

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_tokens += other.cached_tokens
        self.estimated = self.estimated or other.estimated

    def cost(
        self, input_price_per_mtok: float | None, output_price_per_mtok: float | None
    ) -> float | None:
        """USD for these tokens; None when neither price is set (unpriced, not free)."""
        if input_price_per_mtok is None and output_price_per_mtok is None:
            return None
        return (
            self.input_tokens * (input_price_per_mtok or 0)
            + self.output_tokens * (output_price_per_mtok or 0)
        ) / 1_000_000

    def to_responses(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "input_tokens_details": {"cached_tokens": self.cached_tokens},
            "output_tokens": self.output_tokens,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": self.total,
        }


class UsageRecorder:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], ledger: TokenLedger) -> None:
        self._sessions = sessions
        self._ledger = ledger

    async def record(
        self,
        *,
        api_key_id: int,
        model_id: int | None,
        model_name: str,
        response_id: str,
        usage: Usage,
        tool_calls: int,
        upstream_calls: int,
        latency_ms: int,
        status: str,
        cost: float | None = None,
    ) -> None:
        self._ledger.add(api_key_id, usage.total)
        try:
            async with self._sessions() as s:
                s.add(
                    UsageRecord(
                        api_key_id=api_key_id,
                        model_id=model_id,
                        model_name=model_name,
                        response_id=response_id,
                        input_tokens=usage.input_tokens,
                        output_tokens=usage.output_tokens,
                        cached_tokens=usage.cached_tokens,
                        estimated=usage.estimated,
                        tool_calls=tool_calls,
                        upstream_calls=upstream_calls,
                        latency_ms=latency_ms,
                        cost=cost,
                        status=status,
                    )
                )
                await s.commit()
        except Exception:
            log.exception("usage_record_failed", response_id=response_id)
