import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.api.deps import get_runtime, get_session
from electric_castle_gw.auth.keys import Principal, require_api_key
from electric_castle_gw.engine import ResponseRun
from electric_castle_gw.runtime import Runtime
from electric_castle_gw.schemas.docs import (
    SSE_EXAMPLE,
    USAGE_HEADERS,
    ResponseObject,
    error_responses,
)
from electric_castle_gw.schemas.responses import ResponsesRequest

router = APIRouter(prefix="/v1", tags=["Responses"])

REQUEST_EXAMPLES = {
    "simple": {
        "summary": "Simple prompt",
        "value": {"model": "llama-3", "input": "Write a haiku about castles."},
    },
    "streaming": {
        "summary": "Streaming with instructions",
        "value": {
            "model": "llama-3",
            "instructions": "Answer briefly.",
            "input": "What is MCP?",
            "stream": True,
        },
    },
    "function_tool": {
        "summary": "Client-side function tool",
        "value": {
            "model": "llama-3",
            "input": "What's the weather in Rome?",
            "tools": [
                {
                    "type": "function",
                    "name": "get_weather",
                    "parameters": {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                        "required": ["city"],
                    },
                }
            ],
        },
    },
    "mcp_tool": {
        "summary": "Server-side MCP tools",
        "value": {
            "model": "llama-3",
            "input": "What is 40 + 2?",
            "tools": [{"type": "mcp", "server_label": "demo", "require_approval": "never"}],
        },
    },
    "multi_turn": {
        "summary": "Returning a function result",
        "value": {
            "model": "llama-3",
            "input": [
                {"role": "user", "content": "What's the weather in Rome?"},
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "get_weather",
                    "arguments": '{"city":"Rome"}',
                },
                {
                    "type": "function_call_output",
                    "call_id": "call_1",
                    "output": '{"temp_c":21,"sky":"clear"}',
                },
            ],
        },
    },
    "json_schema": {
        "summary": "Structured output",
        "value": {
            "model": "llama-3",
            "input": "Extract: Ada Lovelace, born 1815",
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "person",
                    "schema": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}, "born": {"type": "integer"}},
                        "required": ["name", "born"],
                    },
                }
            },
        },
    },
}


async def _sse(events: AsyncIterator[dict[str, Any]]) -> AsyncIterator[str]:
    async for ev in events:
        yield f"event: {ev['type']}\ndata: {json.dumps(ev, separators=(',', ':'))}\n\n"


@router.post(
    "/responses",
    summary="Create a model response",
    description=(
        "OpenAI Responses API-compatible endpoint. Routes to the backend serving `model`, "
        "after checking that the API key is granted that model and is within its quota and "
        "rate limit.\n\n"
        "With `stream: true` the reply is a `text/event-stream` of Responses events "
        "(`response.created`, `response.output_text.delta`, `response.mcp_call.completed`, "
        "…, `response.completed`). Token usage is reported in the final event.\n\n"
        "When `mcp` tools are present, the gateway runs the tool loop itself (up to "
        "`mcp.max_tool_iterations` rounds) and returns `mcp_list_tools` and `mcp_call` items "
        "before the final message."
    ),
    response_model=None,
    responses={
        200: {
            "model": ResponseObject,
            "description": "The response object (JSON), or an SSE stream when `stream: true`",
            "headers": USAGE_HEADERS,
            "content": {
                "text/event-stream": {"schema": {"type": "string"}, "example": SSE_EXAMPLE}
            },
        },
        **error_responses(400, 401, 404, 429, 502),
    },
)
async def create_response(
    req: Annotated[ResponsesRequest, Body(openapi_examples=REQUEST_EXAMPLES)],
    principal: Principal = Depends(require_api_key),
    session: AsyncSession = Depends(get_session),
    rt: Runtime = Depends(get_runtime),
) -> Response:
    route = await rt.model_router.resolve(session, principal, req.model)
    remaining = await rt.limits.enforce(principal)
    run = ResponseRun(
        req,
        principal,
        route,
        rt.mcp_manager,
        rt.recorder,
        rt.settings.mcp.max_tool_iterations,
    )
    await run.prepare(session)

    if req.stream:
        return StreamingResponse(
            _sse(run.events()),
            media_type="text/event-stream",
            headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
        )

    async for _ in run.events():
        pass
    if run.status == "failed" and run.exception is not None:
        raise run.exception
    headers = {
        "x-ecg-input-tokens": str(run.usage.input_tokens),
        "x-ecg-output-tokens": str(run.usage.output_tokens),
        "x-ecg-tokens-estimated": str(run.usage.estimated).lower(),
    }
    if remaining is not None:
        headers["x-ecg-quota-remaining"] = str(max(0, remaining - run.usage.total))
    return JSONResponse(run.response_object(), headers=headers)
