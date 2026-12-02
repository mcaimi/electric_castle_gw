import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from tests.conftest import ADMIN, parse_sse, text_turn, tool_turn


def make_calc() -> MCPServer:
    srv = MCPServer("calc")

    @srv.tool()
    def add(a: int, b: int) -> str:
        """Add two integers."""
        return str(a + b)

    @srv.tool()
    def secret() -> str:
        """Should only be visible when granted."""
        return "classified"

    @srv.tool()
    def explode() -> str:
        """Always fails."""
        raise ToolError("kaboom")

    return srv


@pytest.fixture
async def mcp_setup(admin, public_app, client, setup):
    public_app.state.runtime.mcp_manager.inprocess["inproc://calc"] = make_calc()
    r = await admin.post(
        "/admin/mcp-servers", headers=ADMIN, json={"label": "calc", "url": "inproc://calc"}
    )
    assert r.status_code == 201, r.text
    r = await admin.patch(
        f"/admin/keys/{setup['key_id']}",
        headers=ADMIN,
        json={"mcp_servers": [{"label": "calc", "allowed_tools": ["add", "explode"]}]},
    )
    assert r.json()["mcp_servers"] == [{"label": "calc", "allowed_tools": ["add", "explode"]}]
    return setup


MCP_TOOL = {
    "type": "mcp",
    "server_label": "calc",
    "server_url": "ignored",
    "require_approval": "never",
}


async def test_server_side_mcp_tool_loop(client, mcp_setup, upstream):
    upstream.turns += [
        tool_turn([("call_1", "calc__add", {"a": 2, "b": 3})], usage=(30, 10)),
        text_turn("The sum is 5", usage=(50, 5)),
    ]
    r = await client.post(
        "/v1/responses",
        headers=mcp_setup["auth"],
        json={"model": "llama-3", "input": "2+3?", "tools": [MCP_TOOL]},
    )
    assert r.status_code == 200, r.text
    out = r.json()["output"]
    assert [i["type"] for i in out] == ["mcp_list_tools", "mcp_call", "message"]
    assert sorted(t["name"] for t in out[0]["tools"]) == ["add", "explode"]  # 'secret' not granted
    assert out[1]["server_label"] == "calc"
    assert out[1]["name"] == "add"
    assert out[1]["output"] == "5"
    assert out[1]["error"] is None
    assert out[2]["content"][0]["text"] == "The sum is 5"
    # usage summed across both upstream calls
    assert r.json()["usage"]["input_tokens"] == 80
    assert r.json()["usage"]["output_tokens"] == 15
    # tools offered upstream are namespaced; second call carries the tool result
    assert sorted(t["function"]["name"] for t in upstream.requests[0]["tools"]) == [
        "calc__add",
        "calc__explode",
    ]
    second = upstream.requests[1]["messages"]
    assert second[-2]["tool_calls"][0]["function"]["name"] == "calc__add"
    assert second[-1] == {"role": "tool", "tool_call_id": "call_1", "content": "5"}


async def test_mcp_tool_error_is_reported_to_model(client, mcp_setup, upstream):
    upstream.turns += [tool_turn([("c1", "calc__explode", {})]), text_turn("sorry")]
    r = await client.post(
        "/v1/responses",
        headers=mcp_setup["auth"],
        json={"model": "llama-3", "input": "x", "tools": [MCP_TOOL]},
    )
    call = r.json()["output"][1]
    assert call["status"] == "failed"
    assert "kaboom" in call["error"]
    assert upstream.requests[1]["messages"][-1]["content"].startswith("Error:")


async def test_request_allowed_tools_narrows_grant(client, mcp_setup, upstream):
    upstream.turns.append(text_turn("ok"))
    tool = {**MCP_TOOL, "allowed_tools": ["add", "secret"]}
    r = await client.post(
        "/v1/responses",
        headers=mcp_setup["auth"],
        json={"model": "llama-3", "input": "x", "tools": [tool]},
    )
    assert [t["name"] for t in r.json()["output"][0]["tools"]] == ["add"]


async def test_mcp_server_not_granted(admin, client, setup, public_app, upstream):
    public_app.state.runtime.mcp_manager.inprocess["inproc://calc"] = make_calc()
    await admin.post(
        "/admin/mcp-servers", headers=ADMIN, json={"label": "calc", "url": "inproc://calc"}
    )
    r = await client.post(
        "/v1/responses",
        headers=setup["auth"],
        json={"model": "llama-3", "input": "x", "tools": [MCP_TOOL]},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "mcp_server_not_found"
    assert upstream.requests == []


async def test_approval_modes_rejected(client, mcp_setup):
    r = await client.post(
        "/v1/responses",
        headers=mcp_setup["auth"],
        json={
            "model": "llama-3",
            "input": "x",
            "tools": [{**MCP_TOOL, "require_approval": "always"}],
        },
    )
    assert r.status_code == 400


async def test_max_iterations(client, mcp_setup, upstream, runtime, monkeypatch):
    monkeypatch.setattr(runtime.settings.mcp, "max_tool_iterations", 2)
    upstream.turns += [
        tool_turn([("c1", "calc__add", {"a": 1, "b": 1})]),
        tool_turn([("c2", "calc__add", {"a": 2, "b": 2})]),
    ]
    r = await client.post(
        "/v1/responses",
        headers=mcp_setup["auth"],
        json={"model": "llama-3", "input": "x", "tools": [MCP_TOOL]},
    )
    assert r.json()["status"] == "incomplete"
    assert r.json()["incomplete_details"] == {"reason": "max_tool_iterations"}


async def test_streaming_mcp_events(client, mcp_setup, upstream):
    upstream.turns += [tool_turn([("c1", "calc__add", {"a": 2, "b": 2})]), text_turn("4")]
    r = await client.post(
        "/v1/responses",
        headers=mcp_setup["auth"],
        json={"model": "llama-3", "input": "x", "tools": [MCP_TOOL], "stream": True},
    )
    types = [e["type"] for e in parse_sse(r.text)]
    for t in (
        "response.mcp_list_tools.completed",
        "response.mcp_call.in_progress",
        "response.mcp_call.completed",
        "response.output_text.delta",
    ):
        assert t in types
    assert (
        "response.function_call_arguments.delta" not in types
    )  # MCP calls aren't leaked as client calls
    assert types[-1] == "response.completed"


async def test_replayed_mcp_call_items(client, mcp_setup, upstream):
    upstream.turns.append(text_turn("done"))
    items = [
        {"role": "user", "content": "2+3?"},
        {
            "type": "mcp_call",
            "id": "mcp_1",
            "server_label": "calc",
            "name": "add",
            "arguments": "{}",
            "output": "5",
        },
        {"role": "assistant", "content": "5"},
        {"role": "user", "content": "thanks"},
    ]
    r = await client.post(
        "/v1/responses", headers=mcp_setup["auth"], json={"model": "llama-3", "input": items}
    )
    assert r.status_code == 200, r.text
    msgs = upstream.requests[0]["messages"]
    assert msgs[1]["tool_calls"][0]["function"]["name"] == "calc__add"
    assert msgs[2] == {"role": "tool", "tool_call_id": "mcp_1", "content": "5"}


# ------------------------------------------------------------- /mcp endpoint


def _mcp_client(public_app, key: str | None) -> Client:
    headers = {"authorization": f"Bearer {key}"} if key else {}
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=public_app), base_url="http://gw", headers=headers
    )
    return Client(streamable_http_client("http://gw/mcp", http_client=http), cache=None)


async def test_aggregator_lists_and_proxies_granted_tools(public_app, mcp_setup):
    async with _mcp_client(public_app, mcp_setup["key"]) as c:
        tools = await c.list_tools()
        assert sorted(t.name for t in tools.tools) == ["calc__add", "calc__explode"]
        res = await c.call_tool("calc__add", {"a": 20, "b": 22})
        assert res.content[0].text == "42"
        assert not res.is_error
        res = await c.call_tool("calc__secret", {})
        assert res.is_error


async def test_aggregator_empty_for_key_without_grants(admin, public_app, client, mcp_setup):
    r = await admin.post(
        "/admin/keys", headers=ADMIN, json={"name": "nogrant", "allow_all_models": True}
    )
    async with _mcp_client(public_app, r.json()["key"]) as c:
        assert (await c.list_tools()).tools == []


async def test_aggregator_rejects_missing_key(client, mcp_setup):
    r = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"accept": "application/json, text/event-stream"},
    )
    assert r.status_code == 401


async def test_openai_sdk_parses_mcp_stream(public_app, mcp_setup, upstream):
    from openai import AsyncOpenAI

    upstream.turns += [tool_turn([("c1", "calc__add", {"a": 1, "b": 2})]), text_turn("3")]
    sdk = AsyncOpenAI(
        api_key=mcp_setup["key"],
        base_url="http://gw/v1",
        http_client=httpx.AsyncClient(transport=httpx.ASGITransport(app=public_app)),
    )
    async with sdk.responses.stream(model="llama-3", input="1+2", tools=[MCP_TOOL]) as stream:
        async for _ in stream:
            pass
        final = await stream.get_final_response()
    assert [o.type for o in final.output] == ["mcp_list_tools", "mcp_call", "message"]
    assert final.output[1].output == "3"
    assert final.output_text == "3"
