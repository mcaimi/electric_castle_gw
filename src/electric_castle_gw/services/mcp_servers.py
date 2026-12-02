from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.crypto import Cipher
from electric_castle_gw.db.models import McpServer
from electric_castle_gw.mcp_support.client_manager import McpClientManager, tool_listing
from electric_castle_gw.schemas.admin import McpServerIn, McpServerPatch
from electric_castle_gw.schemas.docs import McpServerOut, McpToolInfo
from electric_castle_gw.services.common import commit, get_or_404, not_found


def to_out(cipher: Cipher, s: McpServer) -> McpServerOut:
    return McpServerOut(
        id=s.id,
        label=s.label,
        url=s.url,
        description=s.description,
        header_names=sorted(cipher.decrypt_headers(s.headers_enc)),
        enabled=s.enabled,
        created_at=s.created_at,
    )


async def create(session: AsyncSession, cipher: Cipher, body: McpServerIn) -> McpServer:
    s = McpServer(
        label=body.label,
        url=body.url,
        description=body.description,
        headers_enc=cipher.encrypt_headers(body.headers),
        enabled=body.enabled,
    )
    session.add(s)
    await commit(session)
    return s


async def list_all(session: AsyncSession) -> Sequence[McpServer]:
    return (await session.execute(select(McpServer).order_by(McpServer.id))).scalars().all()


async def get(session: AsyncSession, server_id: int) -> McpServer:
    return await get_or_404(session, McpServer, server_id, "MCP server")


async def resolve(session: AsyncSession, ref: str) -> McpServer:
    """Find an MCP server by label, or by id."""
    stmt = select(McpServer).where(McpServer.label == ref)
    s = (await session.execute(stmt)).scalars().first()
    if s is None and ref.isdigit():
        s = await session.get(McpServer, int(ref))
    if s is None:
        raise not_found(f"MCP server '{ref}'")
    return s


async def update(
    session: AsyncSession, cipher: Cipher, s: McpServer, patch: McpServerPatch
) -> McpServer:
    data = patch.model_dump(exclude_unset=True)
    if "headers" in data:
        s.headers_enc = cipher.encrypt_headers(data.pop("headers"))
    for k, v in data.items():
        setattr(s, k, v)
    await commit(session)
    return s


async def delete(session: AsyncSession, s: McpServer) -> None:
    await session.delete(s)
    await commit(session)


async def live_tools(manager: McpClientManager, s: McpServer) -> list[McpToolInfo]:
    manager.invalidate(s.id)
    return [McpToolInfo.model_validate(tool_listing(t)) for t in await manager.list_tools(s)]
