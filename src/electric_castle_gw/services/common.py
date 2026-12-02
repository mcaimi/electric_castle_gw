from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.db.models import Base
from electric_castle_gw.errors import GatewayError


def not_found(what: str) -> GatewayError:
    return GatewayError(404, f"{what} not found", code="not_found")


async def commit(session: AsyncSession) -> None:
    try:
        await session.commit()
    except IntegrityError as e:
        await session.rollback()
        raise GatewayError(409, f"Conflict: {e.orig}", code="conflict") from e


async def get_or_404[T: Base](session: AsyncSession, cls: type[T], id_: int, what: str) -> T:
    obj = await session.get(cls, id_)
    if obj is None:
        raise not_found(what)
    return obj
