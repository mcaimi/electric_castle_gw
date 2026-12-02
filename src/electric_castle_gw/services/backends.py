from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.backends.base import BackendAdapter
from electric_castle_gw.crypto import Cipher
from electric_castle_gw.db.models import Backend, Model
from electric_castle_gw.schemas.admin import BackendIn, BackendPatch
from electric_castle_gw.schemas.docs import BackendOut, DiscoverOut
from electric_castle_gw.services.common import commit, get_or_404, not_found


def to_out(cipher: Cipher, b: Backend) -> BackendOut:
    return BackendOut(
        id=b.id,
        name=b.name,
        kind=b.kind,
        base_url=b.base_url,
        has_api_key=b.api_key_enc is not None,
        header_names=sorted(cipher.decrypt_headers(b.headers_enc)),
        timeout_seconds=b.timeout_seconds,
        enabled=b.enabled,
        created_at=b.created_at,
    )


async def create(session: AsyncSession, cipher: Cipher, body: BackendIn) -> Backend:
    b = Backend(
        name=body.name,
        kind=body.kind,
        base_url=body.base_url,
        api_key_enc=cipher.encrypt(body.api_key),
        headers_enc=cipher.encrypt_headers(body.headers),
        timeout_seconds=body.timeout_seconds,
        enabled=body.enabled,
    )
    session.add(b)
    await commit(session)
    return b


async def list_all(session: AsyncSession) -> Sequence[Backend]:
    return (await session.execute(select(Backend).order_by(Backend.id))).scalars().all()


async def get(session: AsyncSession, backend_id: int) -> Backend:
    return await get_or_404(session, Backend, backend_id, "Backend")


async def resolve(session: AsyncSession, ref: str) -> Backend:
    """Find a backend by id or name."""
    stmt = select(Backend).where(Backend.name == ref)
    if ref.isdigit():
        stmt = select(Backend).where((Backend.id == int(ref)) | (Backend.name == ref))
    b = (await session.execute(stmt)).scalars().first()
    if b is None:
        raise not_found(f"Backend '{ref}'")
    return b


async def update(session: AsyncSession, cipher: Cipher, b: Backend, patch: BackendPatch) -> Backend:
    data = patch.model_dump(exclude_unset=True)
    if "api_key" in data:
        b.api_key_enc = cipher.encrypt(data.pop("api_key"))
    if "headers" in data:
        b.headers_enc = cipher.encrypt_headers(data.pop("headers"))
    for k, v in data.items():
        setattr(b, k, v)
    await commit(session)
    return b


async def delete(session: AsyncSession, b: Backend) -> None:
    await session.delete(b)
    await commit(session)


async def discover(
    session: AsyncSession, adapter: BackendAdapter, b: Backend, *, publish: bool, prefix: str
) -> DiscoverOut:
    """Query the upstream's /models and optionally publish each as a gateway model."""
    upstream_ids = await adapter.list_models(b)
    created: list[str] = []
    if publish:
        existing = set((await session.execute(select(Model.public_name))).scalars())
        for uid in upstream_ids:
            name = prefix + uid
            if name in existing:
                continue
            session.add(Model(public_name=name, backend_id=b.id, upstream_name=uid))
            created.append(name)
        await commit(session)
    return DiscoverOut(upstream_models=upstream_ids, published=created)
