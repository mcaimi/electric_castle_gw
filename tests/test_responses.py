import json

from tests.conftest import ADMIN, parse_sse, text_turn, tool_turn


async def test_text_response_and_usage(admin, client, setup, upstream):
    upstream.turns.append(text_turn("Hello world", usage=(12, 3)))
    r = await client.post(
        "/v1/responses",
        headers=setup["auth"],
        json={
            "model": "llama-3",
            "instructions": "be brief",
            "input": "hi",
            "max_output_tokens": 50,
            "temperature": 0.2,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object"] == "response"
    assert body["status"] == "completed"
    msg = body["output"][0]
    assert msg["type"] == "message"
    assert msg["content"][0] == {
        "type": "output_text",
        "text": "Hello world",
        "annotations": [],
    }
    assert body["usage"]["input_tokens"] == 12
    assert body["usage"]["output_tokens"] == 3
    assert body["usage"]["total_tokens"] == 15
    assert r.headers["x-ecg-input-tokens"] == "12"
    sent = upstream.requests[0]
    assert sent["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "hi"},
    ]
    assert sent["max_tokens"] == 50
    assert sent["temperature"] == 0.2
    assert sent["stream_options"] == {"include_usage": True}

    usage = (await admin.get("/admin/usage", headers=ADMIN, params={"group_by": "key"})).json()[
        "data"
    ]
    assert usage == [
        {
            "api_key_id": setup["key_id"],
            "requests": 1,
            "input_tokens": 12,
            "output_tokens": 3,
            "cached_tokens": 0,
            "tool_calls": 0,
            "avg_latency_ms": usage[0]["avg_latency_ms"],
            "total_tokens": 15,
            "cost": 0.0,
            "unpriced_tokens": 15,
        }
    ]


async def test_usage_cost_uses_prices_in_effect_when_served(admin, client, setup, upstream):
    models = (await admin.get("/admin/models", headers=ADMIN)).json()
    model_id = next(m["id"] for m in models if m["public_name"] == "llama-3")

    async def call(usage: tuple[int, int]) -> None:
        upstream.turns.append(text_turn("ok", usage=usage))
        r = await client.post(
            "/v1/responses", headers=setup["auth"], json={"model": "llama-3", "input": "hi"}
        )
        assert r.status_code == 200, r.text

    await call((1_000, 1_000))  # no price yet: unpriced
    r = await admin.patch(
        f"/admin/models/{model_id}",
        headers=ADMIN,
        json={"input_price_per_mtok": 2.0, "output_price_per_mtok": 10.0},
    )
    assert r.status_code == 200, r.text
    await call((500_000, 100_000))  # 1.0 + 1.0
    r = await admin.patch(
        f"/admin/models/{model_id}", headers=ADMIN, json={"input_price_per_mtok": 4.0}
    )
    await call((250_000, 0))  # 1.0; the earlier request keeps its price

    rows = (await admin.get("/admin/usage", headers=ADMIN, params={"group_by": "model"})).json()[
        "data"
    ]
    assert len(rows) == 1
    assert rows[0]["cost"] == 3.0
    assert rows[0]["unpriced_tokens"] == 2_000


async def test_usage_estimated_when_upstream_omits_it(client, setup, upstream):
    upstream.turns.append(text_turn("some answer text", usage=None))
    r = await client.post(
        "/v1/responses", headers=setup["auth"], json={"model": "llama-3", "input": "hello there"}
    )
    assert r.json()["usage"]["input_tokens"] > 0
    assert r.json()["usage"]["output_tokens"] > 0
    assert r.headers["x-ecg-tokens-estimated"] == "true"


async def test_multi_turn_items_translation(client, setup, upstream):
    upstream.turns.append(text_turn("It is sunny"))
    items = [
        {"role": "developer", "content": "sys"},
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "weather?"}],
        },
        {
            "type": "function_call",
            "call_id": "c1",
            "name": "get_weather",
            "arguments": '{"city":"Rome"}',
        },
        {"type": "function_call_output", "call_id": "c1", "output": "sunny"},
    ]
    tools = [
        {
            "type": "function",
            "name": "get_weather",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
        }
    ]
    r = await client.post(
        "/v1/responses",
        headers=setup["auth"],
        json={"model": "llama-3", "input": items, "tools": tools, "tool_choice": "auto"},
    )
    assert r.status_code == 200, r.text
    sent = upstream.requests[0]
    assert sent["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "weather?"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "get_weather", "arguments": '{"city":"Rome"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "sunny"},
    ]
    assert sent["tools"][0]["function"]["name"] == "get_weather"
    assert sent["tool_choice"] == "auto"


async def test_client_function_call_returned(client, setup, upstream):
    upstream.turns.append(tool_turn([("call_1", "get_weather", {"city": "Rome"})]))
    tools = [{"type": "function", "name": "get_weather", "parameters": {"type": "object"}}]
    r = await client.post(
        "/v1/responses",
        headers=setup["auth"],
        json={"model": "llama-3", "input": "weather?", "tools": tools},
    )
    out = r.json()["output"]
    assert len(out) == 1
    assert out[0]["type"] == "function_call"
    assert out[0]["call_id"] == "call_1"
    assert out[0]["name"] == "get_weather"
    assert json.loads(out[0]["arguments"]) == {"city": "Rome"}
    assert len(upstream.requests) == 1


async def test_streaming_event_sequence(client, setup, upstream):
    upstream.turns.append(text_turn("Hello world", pieces=3))
    r = await client.post(
        "/v1/responses",
        headers=setup["auth"],
        json={"model": "llama-3", "input": "hi", "stream": True},
    )
    assert r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    types = [e["type"] for e in events]
    assert types[:4] == [
        "response.created",
        "response.in_progress",
        "response.output_item.added",
        "response.content_part.added",
    ]
    assert types[-4:] == [
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
        "response.completed",
    ]
    assert (
        "".join(e["delta"] for e in events if e["type"] == "response.output_text.delta")
        == "Hello world"
    )
    assert [e["sequence_number"] for e in events] == list(range(len(events)))
    assert events[-1]["response"]["usage"]["total_tokens"] == 15


async def test_streaming_function_call_events(client, setup, upstream):
    upstream.turns.append(tool_turn([("call_1", "lookup", {"q": "x"})]))
    tools = [{"type": "function", "name": "lookup", "parameters": {"type": "object"}}]
    r = await client.post(
        "/v1/responses",
        headers=setup["auth"],
        json={"model": "llama-3", "input": "go", "tools": tools, "stream": True},
    )
    events = parse_sse(r.text)
    deltas = "".join(
        e["delta"] for e in events if e["type"] == "response.function_call_arguments.delta"
    )
    done = next(e for e in events if e["type"] == "response.function_call_arguments.done")
    assert json.loads(deltas) == json.loads(done["arguments"]) == {"q": "x"}


async def test_upstream_error_is_normalized(client, setup, upstream):
    upstream.status = 500
    r = await client.post(
        "/v1/responses", headers=setup["auth"], json={"model": "llama-3", "input": "hi"}
    )
    assert r.status_code == 502
    assert r.json()["error"]["type"] == "upstream_error"


async def test_invalid_request_is_400_openai_shape(client, setup):
    r = await client.post("/v1/responses", headers=setup["auth"], json={"input": "no model"})
    assert r.status_code == 400
    assert "model" in r.json()["error"]["message"]
    r = await client.post(
        "/v1/responses",
        headers=setup["auth"],
        json={"model": "llama-3", "input": "x", "previous_response_id": "resp_1"},
    )
    assert r.status_code == 400
    assert r.json()["error"]["param"] == "previous_response_id"


async def test_token_quota_enforced(admin, client, setup, upstream):
    r = await admin.post(
        "/admin/keys", headers=ADMIN, json={"name": "q", "models": ["llama-3"], "token_quota": 20}
    )
    auth = {"authorization": f"Bearer {r.json()['key']}"}
    upstream.turns.append(text_turn("a", usage=(15, 10)))
    r = await client.post("/v1/responses", headers=auth, json={"model": "llama-3", "input": "hi"})
    assert r.status_code == 200
    assert r.headers["x-ecg-quota-remaining"] == "0"
    r = await client.post("/v1/responses", headers=auth, json={"model": "llama-3", "input": "hi"})
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "insufficient_quota"


async def test_rpm_limit_enforced(admin, client, setup, upstream):
    r = await admin.post(
        "/admin/keys", headers=ADMIN, json={"name": "r", "models": ["llama-3"], "rpm_limit": 1}
    )
    auth = {"authorization": f"Bearer {r.json()['key']}"}
    upstream.turns.append(text_turn("a"))
    assert (
        await client.post("/v1/responses", headers=auth, json={"model": "llama-3", "input": "hi"})
    ).status_code == 200
    r = await client.post("/v1/responses", headers=auth, json={"model": "llama-3", "input": "hi"})
    assert r.status_code == 429
    assert "retry-after" in r.headers
