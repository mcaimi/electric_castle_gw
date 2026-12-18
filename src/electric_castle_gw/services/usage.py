from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.db.models import UsageRecord as U
from electric_castle_gw.schemas.admin import UsageGroupBy
from electric_castle_gw.schemas.docs import UsageReport, UsageRow


def _aware(value: datetime | None) -> datetime | None:
    """Treat naive datetimes as UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


async def report(
    session: AsyncSession,
    group_by: UsageGroupBy = "key",
    api_key_id: int | None = None,
    model: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> UsageReport:
    since, until = _aware(since), _aware(until)
    groups: dict[str, list[Any]] = {
        "key": [U.api_key_id],
        "model": [U.model_name],
        "key_model": [U.api_key_id, U.model_name],
        "day": [func.date(U.created_at).label("day")],
    }
    cols = groups[group_by]
    stmt = select(
        *cols,
        func.count().label("requests"),
        func.sum(U.input_tokens).label("input_tokens"),
        func.sum(U.output_tokens).label("output_tokens"),
        func.sum(U.cached_tokens).label("cached_tokens"),
        func.sum(U.tool_calls).label("tool_calls"),
        func.avg(U.latency_ms).label("avg_latency_ms"),
        func.sum(U.cost).label("cost"),
        func.sum(case((U.cost.is_(None), U.input_tokens + U.output_tokens), else_=0)).label(
            "unpriced_tokens"
        ),
    ).group_by(*cols)
    if api_key_id is not None:
        stmt = stmt.where(U.api_key_id == api_key_id)
    if model is not None:
        stmt = stmt.where(U.model_name == model)
    if since is not None:
        stmt = stmt.where(U.created_at >= since)
    if until is not None:
        stmt = stmt.where(U.created_at < until)
    rows: list[UsageRow] = []
    for r in (await session.execute(stmt)).mappings():
        d = dict(r)
        d["total_tokens"] = (d["input_tokens"] or 0) + (d["output_tokens"] or 0)
        d["avg_latency_ms"] = round(float(d["avg_latency_ms"] or 0), 1)
        d["cost"] = round(float(d["cost"] or 0), 6)
        d["unpriced_tokens"] = int(d["unpriced_tokens"] or 0)
        if "day" in d:
            d["day"] = str(d["day"])
        rows.append(UsageRow(**d))
    return UsageReport(group_by=group_by, data=rows)
