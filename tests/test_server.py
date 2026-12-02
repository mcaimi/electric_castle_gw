import asyncio
import socket

import httpx
from pydantic import SecretStr

from electric_castle_gw.config import AdminListenerSettings, PublicListenerSettings
from electric_castle_gw.server import serve

ADMIN = {"authorization": "Bearer test-admin"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def listen_settings(settings, public_port: int, admin_port: int):
    return settings.model_copy(
        update={
            "public": PublicListenerSettings(host="127.0.0.1", port=public_port),
            "admin": AdminListenerSettings(
                host="127.0.0.1", port=admin_port, api_key=SecretStr("test-admin")
            ),
        }
    )


async def wait_up(url: str) -> None:
    async with httpx.AsyncClient() as c:
        for _ in range(100):
            try:
                if (await c.get(url)).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.05)
    raise AssertionError(f"{url} never came up")


async def test_two_listeners(settings):
    pub, adm = free_port(), free_port()
    servers: list = []
    task = asyncio.create_task(serve(listen_settings(settings, pub, adm), servers_out=servers))
    try:
        await wait_up(f"http://127.0.0.1:{pub}/healthz")
        await wait_up(f"http://127.0.0.1:{adm}/healthz")
        async with httpx.AsyncClient() as c:
            r = await c.post(
                f"http://127.0.0.1:{adm}/admin/keys",
                headers=ADMIN,
                json={"name": "k", "allow_all_models": True},
            )
            assert r.status_code == 201
            key = r.json()["key"]
            assert (
                await c.get(f"http://127.0.0.1:{pub}/admin/keys", headers=ADMIN)
            ).status_code == 404
            r = await c.get(
                f"http://127.0.0.1:{pub}/v1/models", headers={"authorization": f"Bearer {key}"}
            )
            assert r.status_code == 200
            assert r.json() == {"object": "list", "data": []}
            assert (await c.get(f"http://127.0.0.1:{adm}/v1/models")).status_code == 404
    finally:
        for s in servers:
            s.should_exit = True
        assert await asyncio.wait_for(task, 10) == 0


async def test_admin_listener_can_be_disabled(settings):
    pub, adm = free_port(), free_port()
    s = listen_settings(settings, pub, adm)
    s = s.model_copy(update={"admin": s.admin.model_copy(update={"enabled": False})})
    servers: list = []
    task = asyncio.create_task(serve(s, servers_out=servers))
    try:
        await wait_up(f"http://127.0.0.1:{pub}/healthz")
        assert len(servers) == 1
        async with httpx.AsyncClient() as c:
            try:
                await c.get(f"http://127.0.0.1:{adm}/healthz")
                raise AssertionError("admin listener should not be running")
            except httpx.ConnectError:
                pass
    finally:
        for srv in servers:
            srv.should_exit = True
        assert await asyncio.wait_for(task, 10) == 0


async def test_bind_failure_stops_everything(settings):
    pub = free_port()
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        adm = busy.getsockname()[1]
        code = await asyncio.wait_for(serve(listen_settings(settings, pub, adm)), 10)
    assert code == 1
