"""Admin REST API: manage backends, models, API keys, MCP servers and inspect usage."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.api.deps import get_runtime, get_session
from electric_castle_gw.auth.admin import require_admin
from electric_castle_gw.runtime import Runtime
from electric_castle_gw.schemas.admin import (
    BackendIn,
    BackendPatch,
    DiscoverIn,
    KeyIn,
    KeyPatch,
    McpServerIn,
    McpServerPatch,
    ModelIn,
    ModelPatch,
    UsageGroupBy,
)
from electric_castle_gw.schemas.docs import (
    AdminModelOut,
    BackendOut,
    DiscoverOut,
    KeyCreatedOut,
    KeyOut,
    McpServerOut,
    McpToolInfo,
    UsageReport,
    error_responses,
)
from electric_castle_gw.services import backends, keys, mcp_servers, models, usage

router = APIRouter(
    prefix="/admin", dependencies=[Depends(require_admin)], responses=error_responses(401)
)

B, M, K, S, U = (
    "Admin: Backends",
    "Admin: Models",
    "Admin: API keys",
    "Admin: MCP servers",
    "Admin: Usage",
)

Session = Depends(get_session)
Rt = Depends(get_runtime)


def _no_content() -> Response:
    return Response(status_code=204)


# ---------------------------------------------------------------- backends


@router.post(
    "/backends",
    status_code=201,
    tags=[B],
    response_model=BackendOut,
    summary="Register an inference backend",
    responses=error_responses(409),
)
async def create_backend(
    body: BackendIn, session: AsyncSession = Session, rt: Runtime = Rt
) -> BackendOut:
    return backends.to_out(rt.cipher, await backends.create(session, rt.cipher, body))


@router.get("/backends", tags=[B], response_model=list[BackendOut], summary="List backends")
async def list_backends(session: AsyncSession = Session, rt: Runtime = Rt) -> list[BackendOut]:
    return [backends.to_out(rt.cipher, b) for b in await backends.list_all(session)]


@router.get(
    "/backends/{backend_id}",
    tags=[B],
    response_model=BackendOut,
    summary="Get a backend",
    responses=error_responses(404),
)
async def get_backend(
    backend_id: int, session: AsyncSession = Session, rt: Runtime = Rt
) -> BackendOut:
    return backends.to_out(rt.cipher, await backends.get(session, backend_id))


@router.patch(
    "/backends/{backend_id}",
    tags=[B],
    response_model=BackendOut,
    summary="Update a backend",
    responses=error_responses(404, 409),
)
async def update_backend(
    backend_id: int, body: BackendPatch, session: AsyncSession = Session, rt: Runtime = Rt
) -> BackendOut:
    b = await backends.update(session, rt.cipher, await backends.get(session, backend_id), body)
    return backends.to_out(rt.cipher, b)


@router.delete(
    "/backends/{backend_id}",
    status_code=204,
    tags=[B],
    summary="Delete a backend and its models",
    responses=error_responses(404),
)
async def delete_backend(backend_id: int, session: AsyncSession = Session) -> Response:
    await backends.delete(session, await backends.get(session, backend_id))
    return _no_content()


@router.post(
    "/backends/{backend_id}/discover",
    tags=[B],
    response_model=DiscoverOut,
    summary="Discover and publish upstream models",
    responses=error_responses(404, 502),
)
async def discover_models(
    backend_id: int,
    body: DiscoverIn | None = None,
    session: AsyncSession = Session,
    rt: Runtime = Rt,
) -> DiscoverOut:
    body = body or DiscoverIn()
    b = await backends.get(session, backend_id)
    return await backends.discover(
        session, rt.adapters[b.kind], b, publish=body.publish, prefix=body.prefix
    )


# ------------------------------------------------------------------ models


@router.post(
    "/models",
    status_code=201,
    tags=[M],
    response_model=AdminModelOut,
    summary="Publish a model (or alias)",
    responses=error_responses(404, 409),
)
async def create_model(body: ModelIn, session: AsyncSession = Session) -> AdminModelOut:
    return models.to_out(await models.create(session, body))


@router.get(
    "/models", tags=[M], response_model=list[AdminModelOut], summary="List published models"
)
async def list_models(session: AsyncSession = Session) -> list[AdminModelOut]:
    return [models.to_out(m) for m in await models.list_all(session)]


@router.patch(
    "/models/{model_id}",
    tags=[M],
    response_model=AdminModelOut,
    summary="Update a model",
    responses=error_responses(404, 409),
)
async def update_model(
    model_id: int, body: ModelPatch, session: AsyncSession = Session
) -> AdminModelOut:
    return models.to_out(await models.update(session, await models.get(session, model_id), body))


@router.delete(
    "/models/{model_id}",
    status_code=204,
    tags=[M],
    summary="Delete a model",
    responses=error_responses(404),
)
async def delete_model(model_id: int, session: AsyncSession = Session) -> Response:
    await models.delete(session, await models.get(session, model_id))
    return _no_content()


# ------------------------------------------------------------- MCP servers


@router.post(
    "/mcp-servers",
    status_code=201,
    tags=[S],
    response_model=McpServerOut,
    summary="Register an MCP server",
    responses=error_responses(409),
)
async def create_mcp_server(
    body: McpServerIn, session: AsyncSession = Session, rt: Runtime = Rt
) -> McpServerOut:
    return mcp_servers.to_out(rt.cipher, await mcp_servers.create(session, rt.cipher, body))


@router.get("/mcp-servers", tags=[S], response_model=list[McpServerOut], summary="List MCP servers")
async def list_mcp_servers(session: AsyncSession = Session, rt: Runtime = Rt) -> list[McpServerOut]:
    return [mcp_servers.to_out(rt.cipher, s) for s in await mcp_servers.list_all(session)]


@router.patch(
    "/mcp-servers/{server_id}",
    tags=[S],
    response_model=McpServerOut,
    summary="Update an MCP server",
    responses=error_responses(404, 409),
)
async def update_mcp_server(
    server_id: int, body: McpServerPatch, session: AsyncSession = Session, rt: Runtime = Rt
) -> McpServerOut:
    s = await mcp_servers.get(session, server_id)
    s = await mcp_servers.update(session, rt.cipher, s, body)
    rt.mcp_manager.invalidate(s.id)
    return mcp_servers.to_out(rt.cipher, s)


@router.delete(
    "/mcp-servers/{server_id}",
    status_code=204,
    tags=[S],
    summary="Delete an MCP server",
    responses=error_responses(404),
)
async def delete_mcp_server(
    server_id: int, session: AsyncSession = Session, rt: Runtime = Rt
) -> Response:
    await mcp_servers.delete(session, await mcp_servers.get(session, server_id))
    rt.mcp_manager.invalidate(server_id)
    rt.authenticator.invalidate()
    return _no_content()


@router.get(
    "/mcp-servers/{server_id}/tools",
    tags=[S],
    response_model=list[McpToolInfo],
    summary="List an MCP server's tools (live)",
    responses=error_responses(404, 502),
)
async def list_mcp_server_tools(
    server_id: int, session: AsyncSession = Session, rt: Runtime = Rt
) -> list[McpToolInfo]:
    return await mcp_servers.live_tools(rt.mcp_manager, await mcp_servers.get(session, server_id))


# ---------------------------------------------------------------- API keys


@router.post(
    "/keys",
    status_code=201,
    tags=[K],
    response_model=KeyCreatedOut,
    summary="Create an API key",
    responses=error_responses(400),
)
async def create_key(body: KeyIn, session: AsyncSession = Session) -> KeyCreatedOut:
    k, plaintext = await keys.create(session, body)
    out = await keys.to_out(session, k)
    return KeyCreatedOut(**out.model_dump(), key=plaintext)


@router.get("/keys", tags=[K], response_model=list[KeyOut], summary="List API keys")
async def list_keys(session: AsyncSession = Session) -> list[KeyOut]:
    return [await keys.to_out(session, k) for k in await keys.list_all(session)]


@router.get(
    "/keys/{key_id}",
    tags=[K],
    response_model=KeyOut,
    summary="Get an API key",
    responses=error_responses(404),
)
async def get_key(key_id: int, session: AsyncSession = Session) -> KeyOut:
    return await keys.to_out(session, await keys.get(session, key_id))


@router.patch(
    "/keys/{key_id}",
    tags=[K],
    response_model=KeyOut,
    summary="Update a key's grants and limits",
    responses=error_responses(400, 404),
)
async def update_key(
    key_id: int, body: KeyPatch, session: AsyncSession = Session, rt: Runtime = Rt
) -> KeyOut:
    k = await keys.update(session, await keys.get(session, key_id), body)
    rt.authenticator.invalidate()
    return await keys.to_out(session, k)


@router.delete(
    "/keys/{key_id}",
    status_code=204,
    tags=[K],
    summary="Revoke an API key",
    responses=error_responses(404),
)
async def revoke_key(key_id: int, session: AsyncSession = Session, rt: Runtime = Rt) -> Response:
    await keys.revoke(session, await keys.get(session, key_id))
    rt.authenticator.invalidate()
    return _no_content()


# ------------------------------------------------------------------- usage


@router.get(
    "/usage",
    tags=[U],
    response_model=UsageReport,
    response_model_exclude_unset=True,
    summary="Aggregated token usage",
)
async def usage_report(
    group_by: UsageGroupBy = "key",
    api_key_id: int | None = None,
    model: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    session: AsyncSession = Session,
) -> UsageReport:
    return await usage.report(session, group_by, api_key_id, model, since, until)
