import asyncio
import json
from collections.abc import Callable
from contextlib import asynccontextmanager

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from electric_castle_gw.apps import create_admin_app, create_public_app
from electric_castle_gw.config import AdminListenerSettings, SecuritySettings, Settings
from electric_castle_gw.runtime import Runtime

ADMIN = {"authorization": "Bearer test-admin"}


class FakeUpstream:
    """Scripted OpenAI-compatible upstream. Each queued turn is a list of chunk dicts (or a callable
    producing them from the request body). Records every request body it receives."""

    def __init__(self) -> None:
        self.turns: list[list[dict] | Callable[[dict], list[dict]]] = []
        self.requests: list[dict] = []
        self.models = ["llama-3", "qwen-2"]
        self.status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200, json={"object": "list", "data": [{"id": m} for m in self.models]}
            )
        body = json.loads(request.content)
        self.requests.append(body)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "boom"}})
        turn = self.turns.pop(0)
        chunks = turn(body) if callable(turn) else turn
        sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(
            200, content=sse.encode(), headers={"content-type": "text/event-stream"}
        )


def text_turn(text: str, usage: tuple[int, int] | None = (10, 5), pieces: int = 2) -> list[dict]:
    step = max(1, len(text) // pieces)
    chunks = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": text[i : i + step]}}]}
        for i in range(0, len(text), step)
    ]
    chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
    if usage:
        chunks.append(
            {"choices": [], "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}}
        )
    return chunks


def tool_turn(calls: list[tuple[str, str, dict]], usage=(20, 8)) -> list[dict]:
    chunks = []
    for i, (cid, name, args) in enumerate(calls):
        a = json.dumps(args)
        chunks.append(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": i,
                                    "id": cid,
                                    "type": "function",
                                    "function": {"name": name, "arguments": ""},
                                }
                            ]
                        },
                    }
                ]
            }
        )
        chunks.append(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {"index": i, "function": {"arguments": a[: len(a) // 2]}}
                            ]
                        },
                    }
                ]
            }
        )
        chunks.append(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {"index": i, "function": {"arguments": a[len(a) // 2 :]}}
                            ]
                        },
                    }
                ]
            }
        )
    chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
    chunks.append(
        {"choices": [], "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}}
    )
    return chunks


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        admin=AdminListenerSettings(api_key=SecretStr("test-admin")),
        security=SecuritySettings(encryption_key=SecretStr(Fernet.generate_key().decode())),
    )


@asynccontextmanager
async def running(rt: Runtime):
    """Enter ``rt.started()`` in a dedicated task: anyio scopes inside it must be exited by the
    task that entered them, and pytest-asyncio tears fixtures down from a different task."""
    ready, stop = asyncio.Event(), asyncio.Event()
    failure: list[BaseException] = []

    async def host() -> None:
        try:
            async with rt.started():
                ready.set()
                await stop.wait()
        except BaseException as exc:
            failure.append(exc)
            ready.set()

    task = asyncio.create_task(host())
    await ready.wait()
    if failure:
        raise failure[0]
    try:
        yield rt
    finally:
        stop.set()
        await task


@pytest.fixture
async def runtime(settings, upstream):
    rt = Runtime(
        settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream.handler))
    )
    async with running(rt):
        yield rt


@pytest.fixture
def public_app(runtime):
    return create_public_app(runtime)


@pytest.fixture
def admin_app(runtime):
    return create_admin_app(runtime)


@pytest.fixture
async def client(public_app):
    """Client for the public (inference) listener."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=public_app), base_url="http://gw"
    ) as c:
        yield c


@pytest.fixture
async def admin(admin_app):
    """Client for the admin listener."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_app), base_url="http://admin"
    ) as c:
        yield c


@pytest.fixture
async def setup(admin):
    """Backend with two published models, and a key allowed to use only llama-3."""
    r = await admin.post(
        "/admin/backends",
        headers=ADMIN,
        json={"name": "local", "base_url": "http://up/v1", "api_key": "sk-up"},
    )
    assert r.status_code == 201, r.text
    r = await admin.post(f"/admin/backends/{r.json()['id']}/discover", headers=ADMIN, json={})
    assert r.json()["published"] == ["llama-3", "qwen-2"]
    r = await admin.post(
        "/admin/keys", headers=ADMIN, json={"name": "alice", "models": ["llama-3"]}
    )
    assert r.status_code == 201, r.text
    return {
        "key": r.json()["key"],
        "key_id": r.json()["id"],
        "auth": {"authorization": f"Bearer {r.json()['key']}"},
    }


def parse_sse(text: str) -> list[dict]:
    return [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:")]
