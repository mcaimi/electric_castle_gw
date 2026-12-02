from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.api.deps import get_runtime, get_session
from electric_castle_gw.auth.keys import Principal, require_api_key
from electric_castle_gw.db.models import Model
from electric_castle_gw.errors import model_not_found
from electric_castle_gw.runtime import Runtime
from electric_castle_gw.schemas.docs import ModelList, ModelObject, error_responses

router = APIRouter(prefix="/v1", tags=["Models"])


def _model_obj(m: Model) -> ModelObject:
    return ModelObject(
        id=m.public_name, created=int(m.created_at.timestamp()), owned_by=m.backend.name
    )


@router.get(
    "/models",
    response_model=ModelList,
    summary="List models available to this key",
    responses=error_responses(401),
)
async def list_models(
    principal: Principal = Depends(require_api_key),
    session: AsyncSession = Depends(get_session),
    rt: Runtime = Depends(get_runtime),
) -> ModelList:
    return ModelList(
        data=[_model_obj(m) for m in await rt.model_router.list_for(session, principal)]
    )


@router.get(
    "/models/{model_id:path}",
    response_model=ModelObject,
    summary="Retrieve a model",
    responses=error_responses(401, 404),
)
async def get_model(
    model_id: str,
    principal: Principal = Depends(require_api_key),
    session: AsyncSession = Depends(get_session),
    rt: Runtime = Depends(get_runtime),
) -> ModelObject:
    for m in await rt.model_router.list_for(session, principal):
        if m.public_name == model_id:
            return _model_obj(m)
    raise model_not_found(model_id)
