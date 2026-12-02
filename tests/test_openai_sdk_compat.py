"""Wire-compatibility checks using the official OpenAI Python SDK as the client."""

import httpx
import pytest
from openai import AsyncOpenAI, NotFoundError

from tests.conftest import text_turn, tool_turn


@pytest.fixture
def sdk(public_app, setup):
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app))
    return AsyncOpenAI(api_key=setup["key"], base_url="http://gw/v1", http_client=http)


async def test_sdk_create(sdk, upstream):
    upstream.turns.append(text_turn("Hi from the gateway"))
    resp = await sdk.responses.create(model="llama-3", input="hello")
    assert resp.output_text == "Hi from the gateway"
    assert resp.usage.total_tokens == 15


async def test_sdk_stream(sdk, upstream):
    upstream.turns.append(text_turn("streamed text", pieces=4))
    text = ""
    final = None
    async with sdk.responses.stream(model="llama-3", input="hello") as stream:
        async for ev in stream:
            if ev.type == "response.output_text.delta":
                text += ev.delta
        final = await stream.get_final_response()
    assert text == "streamed text" == final.output_text


async def test_sdk_function_call(sdk, upstream):
    upstream.turns.append(tool_turn([("call_9", "get_time", {"tz": "UTC"})]))
    resp = await sdk.responses.create(
        model="llama-3",
        input="time?",
        tools=[
            {
                "type": "function",
                "name": "get_time",
                "parameters": {"type": "object"},
                "strict": False,
            }
        ],
    )
    assert resp.output[0].type == "function_call"
    assert resp.output[0].call_id == "call_9"


async def test_sdk_models_and_errors(sdk):
    models = [m.id async for m in sdk.models.list()]
    assert models == ["llama-3"]
    with pytest.raises(NotFoundError):
        await sdk.responses.create(model="qwen-2", input="x")
