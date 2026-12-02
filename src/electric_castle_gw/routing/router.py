"""Resolve a public model name to its Model/Backend/adapter, enforcing the key's model ACL."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.auth.keys import Principal
from electric_castle_gw.backends.base import BackendAdapter
from electric_castle_gw.db.models import Backend, Model
from electric_castle_gw.errors import model_not_found


@dataclass
class Route:
    model: Model
    backend: Backend
    adapter: BackendAdapter


class ModelRouter:
    def __init__(self, adapters: dict[str, BackendAdapter]):
        self.adapters = adapters

    async def resolve(self, session: AsyncSession, principal: Principal, public_name: str) -> Route:
        model = (
            await session.execute(select(Model).where(Model.public_name == public_name))
        ).scalar_one_or_none()
        # Unknown, disabled and forbidden models are indistinguishable to the caller.
        if (
            model is None
            or not model.enabled
            or not model.backend.enabled
            or not principal.can_use_model(model.id)
            or model.backend.kind not in self.adapters
        ):
            raise model_not_found(public_name)
        return Route(model=model, backend=model.backend, adapter=self.adapters[model.backend.kind])

    async def list_for(self, session: AsyncSession, principal: Principal) -> list[Model]:
        rows = (
            await session.execute(select(Model).join(Backend).where(Model.enabled, Backend.enabled))
        ).scalars()
        return [m for m in rows if principal.can_use_model(m.id)]
