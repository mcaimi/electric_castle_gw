from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.db.models import Backend, Model
from electric_castle_gw.schemas.admin import ModelIn, ModelPatch
from electric_castle_gw.schemas.docs import AdminModelOut
from electric_castle_gw.services.common import commit, get_or_404, not_found


def to_out(m: Model) -> AdminModelOut:
    return AdminModelOut(
        id=m.id,
        public_name=m.public_name,
        backend_id=m.backend_id,
        upstream_name=m.upstream_name,
        context_window=m.context_window,
        input_price_per_mtok=m.input_price_per_mtok,
        output_price_per_mtok=m.output_price_per_mtok,
        enabled=m.enabled,
        created_at=m.created_at,
    )


async def create(session: AsyncSession, body: ModelIn) -> Model:
    await get_or_404(session, Backend, body.backend_id, "Backend")
    m = Model(**body.model_dump())
    session.add(m)
    await commit(session)
    return m


async def list_all(session: AsyncSession) -> Sequence[Model]:
    return (await session.execute(select(Model).order_by(Model.id))).scalars().all()


async def get(session: AsyncSession, model_id: int) -> Model:
    return await get_or_404(session, Model, model_id, "Model")


async def resolve(session: AsyncSession, ref: str) -> Model:
    """Find a model by public name, or by id."""
    m = (await session.execute(select(Model).where(Model.public_name == ref))).scalars().first()
    if m is None and ref.isdigit():
        m = await session.get(Model, int(ref))
    if m is None:
        raise not_found(f"Model '{ref}'")
    return m


async def update(session: AsyncSession, m: Model, patch: ModelPatch) -> Model:
    data = patch.model_dump(exclude_unset=True)
    if "backend_id" in data:
        await get_or_404(session, Backend, data["backend_id"], "Backend")
    for k, v in data.items():
        setattr(m, k, v)
    await commit(session)
    return m


async def delete(session: AsyncSession, m: Model) -> None:
    await session.delete(m)
    await commit(session)
