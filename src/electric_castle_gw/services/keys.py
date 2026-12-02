from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.auth.keys import PREFIX_LEN, generate_key
from electric_castle_gw.db.models import ApiKey, ApiKeyMcpServer, ApiKeyModel, McpServer, Model
from electric_castle_gw.errors import GatewayError
from electric_castle_gw.schemas.admin import KeyIn, KeyPatch, McpGrantIn
from electric_castle_gw.schemas.docs import KeyOut, McpGrantOut
from electric_castle_gw.services.common import commit, get_or_404, not_found
from electric_castle_gw.usage.quota import tokens_used


async def to_out(session: AsyncSession, k: ApiKey) -> KeyOut:
    model_ids = [g.model_id for g in k.model_grants]
    server_ids = [g.mcp_server_id for g in k.mcp_grants]
    names: dict[int, str] = {}
    labels: dict[int, str] = {}
    if model_ids:
        rows = await session.execute(
            select(Model.id, Model.public_name).where(Model.id.in_(model_ids))
        )
        names = {i: n for i, n in rows.all()}
    if server_ids:
        rows = await session.execute(
            select(McpServer.id, McpServer.label).where(McpServer.id.in_(server_ids))
        )
        labels = {i: n for i, n in rows.all()}
    return KeyOut(
        id=k.id,
        name=k.name,
        owner=k.owner,
        prefix=k.prefix,
        enabled=k.enabled,
        allow_all_models=k.allow_all_models,
        models=sorted(names[i] for i in model_ids if i in names),
        mcp_servers=[
            McpGrantOut(label=labels.get(g.mcp_server_id), allowed_tools=g.allowed_tools)
            for g in k.mcp_grants
        ],
        token_quota=k.token_quota,
        tokens_used=await tokens_used(session, k.id),
        rpm_limit=k.rpm_limit,
        expires_at=k.expires_at,
        created_at=k.created_at,
    )


async def _set_grants(
    session: AsyncSession,
    k: ApiKey,
    models: list[str] | None,
    servers: list[McpGrantIn] | None,
) -> None:
    if models is not None:
        stmt = select(Model.public_name, Model.id).where(Model.public_name.in_(models))
        by_name = {n: i for n, i in (await session.execute(stmt)).all()}
        missing = set(models) - set(by_name)
        if missing:
            raise GatewayError(400, f"Unknown models: {sorted(missing)}", param="models")
        wanted = [by_name[n] for n in dict.fromkeys(models)]
        # Edit in place: replacing the collection would INSERT before DELETE and trip the
        # (api_key_id, model_id) unique constraint for grants that are kept.
        k.model_grants = [g for g in k.model_grants if g.model_id in wanted]
        have = {g.model_id for g in k.model_grants}
        k.model_grants.extend(ApiKeyModel(model_id=m) for m in wanted if m not in have)
    if servers is not None:
        labels = [s.label for s in servers]
        stmt2 = select(McpServer.label, McpServer.id).where(McpServer.label.in_(labels))
        by_label = {n: i for n, i in (await session.execute(stmt2)).all()}
        missing = set(labels) - set(by_label)
        if missing:
            raise GatewayError(400, f"Unknown MCP servers: {sorted(missing)}", param="mcp_servers")
        wanted_tools = {by_label[s.label]: s.allowed_tools for s in servers}
        k.mcp_grants = [g for g in k.mcp_grants if g.mcp_server_id in wanted_tools]
        for g in k.mcp_grants:
            g.allowed_tools = wanted_tools[g.mcp_server_id]
        have_servers = {g.mcp_server_id for g in k.mcp_grants}
        k.mcp_grants.extend(
            ApiKeyMcpServer(mcp_server_id=sid, allowed_tools=tools)
            for sid, tools in wanted_tools.items()
            if sid not in have_servers
        )


async def create(session: AsyncSession, body: KeyIn) -> tuple[ApiKey, str]:
    """Create a key; returns the row and the plaintext token (never stored)."""
    plaintext, prefix, digest = generate_key()
    k = ApiKey(
        name=body.name,
        owner=body.owner,
        prefix=prefix,
        key_hash=digest,
        allow_all_models=body.allow_all_models,
        token_quota=body.token_quota,
        rpm_limit=body.rpm_limit,
        expires_at=body.expires_at,
        model_grants=[],
        mcp_grants=[],
    )
    await _set_grants(session, k, body.models, body.mcp_servers)
    session.add(k)
    await commit(session)
    return k, plaintext


async def list_all(session: AsyncSession) -> Sequence[ApiKey]:
    return (await session.execute(select(ApiKey).order_by(ApiKey.id))).scalars().all()


async def get(session: AsyncSession, key_id: int) -> ApiKey:
    return await get_or_404(session, ApiKey, key_id, "API key")


async def resolve(session: AsyncSession, ref: str) -> ApiKey:
    """Find a key by id, by prefix, or by its full token."""
    k = (
        (await session.execute(select(ApiKey).where(ApiKey.prefix == ref[:PREFIX_LEN])))
        .scalars()
        .first()
    )
    if k is None and ref.isdigit():
        k = await session.get(ApiKey, int(ref))
    if k is None:
        raise not_found(f"API key '{ref}'")
    return k


async def update(session: AsyncSession, k: ApiKey, patch: KeyPatch) -> ApiKey:
    fields = patch.model_fields_set
    await _set_grants(
        session,
        k,
        patch.models if "models" in fields else None,
        patch.mcp_servers if "mcp_servers" in fields else None,
    )
    for f, v in patch.model_dump(exclude_unset=True, exclude={"models", "mcp_servers"}).items():
        setattr(k, f, v)
    await commit(session)
    return k


async def revoke(session: AsyncSession, k: ApiKey) -> None:
    """Disable a key. Usage history is retained."""
    k.enabled = False
    await commit(session)
