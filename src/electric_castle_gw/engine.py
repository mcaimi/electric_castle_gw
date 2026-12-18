"""Executes one Responses API request against a Chat Completions upstream.

The engine always streams from the upstream and produces Responses API stream events; the
non-streaming endpoint simply drains the events and returns the final response object. This keeps
a single code path for text, client function calls, and the server-side MCP tool loop."""

import asyncio
import json
import secrets
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from electric_castle_gw.auth.keys import Principal
from electric_castle_gw.db.models import McpServer
from electric_castle_gw.errors import GatewayError
from electric_castle_gw.mcp_support.client_manager import (
    McpClientManager,
    namespaced,
    result_to_text,
    tool_listing,
    tool_to_openai,
)
from electric_castle_gw.routing.router import Route
from electric_castle_gw.schemas.responses import McpToolSpec, ResponsesRequest
from electric_castle_gw.translate import (
    build_chat_payload,
    function_tools_to_chat,
    input_to_messages,
)
from electric_castle_gw.usage.counter import count_text, estimate_prompt_tokens
from electric_castle_gw.usage.recorder import Usage, UsageRecorder

log = structlog.get_logger(__name__)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(16)}"


@dataclass
class _ToolCallState:
    call_id: str
    name: str = ""
    arguments: str = ""
    kind: str | None = None  # "mcp" | "client"
    item: dict[str, Any] | None = None
    output_index: int | None = None


@dataclass
class _Turn:
    text: str = ""
    tool_calls: dict[int, _ToolCallState] = field(default_factory=dict)
    finish_reason: str | None = None
    usage: Usage | None = None


class ResponseRun:
    def __init__(
        self,
        req: ResponsesRequest,
        principal: Principal,
        route: Route,
        mcp: McpClientManager,
        recorder: UsageRecorder,
        max_tool_iterations: int,
    ) -> None:
        self.req = req
        self.recorder = recorder
        self.max_tool_iterations = max_tool_iterations
        self.principal = principal
        self.route = route
        self.mcp = mcp
        self.id = new_id("resp")
        self.created_at = int(time.time())
        self.output: list[dict[str, Any]] = []
        self.usage = Usage()
        self.status = "in_progress"
        self.error: dict[str, Any] | None = None
        self.exception: GatewayError | None = None
        self.incomplete_details: dict[str, Any] | None = None
        self._seq = 0
        self._messages: list[dict[str, Any]] = []
        self._tools: list[dict[str, Any]] = []
        self._mcp_map: dict[str, tuple[McpServer, str]] = {}
        self._tool_calls_executed = 0
        self._upstream_calls = 0
        self._pending_list_items: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ setup

    async def prepare(self, session: AsyncSession) -> None:
        """Validate the request and resolve MCP servers before any response bytes are sent,
        so configuration errors surface as proper HTTP errors even for streaming requests."""
        if self.req.previous_response_id:
            raise GatewayError(
                400,
                "previous_response_id is not supported: this gateway is stateless; "
                "send the full conversation in `input`",
                param="previous_response_id",
            )
        self._messages = input_to_messages(self.req)
        self._tools = function_tools_to_chat(self.req.tools)
        client_names = {t["function"]["name"] for t in self._tools}

        specs = [
            McpToolSpec.model_validate(t) for t in (self.req.tools or []) if t.get("type") == "mcp"
        ]
        seen: set[str] = set()
        for spec in specs:
            if spec.server_label in seen:
                raise GatewayError(
                    400, f"Duplicate MCP server_label '{spec.server_label}'", param="tools"
                )
            seen.add(spec.server_label)
            if spec.require_approval not in (None, "never"):
                raise GatewayError(
                    400, "Only require_approval='never' is supported for MCP tools", param="tools"
                )
            server = (
                await session.execute(select(McpServer).where(McpServer.label == spec.server_label))
            ).scalar_one_or_none()
            if (
                server is None
                or not server.enabled
                or not self.principal.can_use_mcp_server(server.id)
            ):
                raise GatewayError(
                    400,
                    f"MCP server '{spec.server_label}' does not exist "
                    "or you do not have access to it",
                    param="tools",
                    code="mcp_server_not_found",
                )
            requested = spec.allowed_tools
            if isinstance(requested, dict):
                requested = requested.get("tool_names")
            tools = [
                t
                for t in await self.mcp.list_tools(server)
                if self.principal.can_use_mcp_tool(server.id, t.name)
                and (requested is None or t.name in requested)
            ]
            for t in tools:
                fname = namespaced(server.label, t.name)
                if fname in client_names:
                    raise GatewayError(
                        400,
                        f"Function tool name '{fname}' collides with an MCP tool",
                        param="tools",
                    )
                self._mcp_map[fname] = (server, t.name)
                self._tools.append(tool_to_openai(server.label, t))
            self._pending_list_items.append(
                {
                    "id": new_id("mcpl"),
                    "type": "mcp_list_tools",
                    "server_label": server.label,
                    "tools": [tool_listing(t) for t in tools],
                    "error": None,
                }
            )

    # ---------------------------------------------------------------- events

    def _event(self, type_: str, **data: Any) -> dict[str, Any]:
        ev = {"type": type_, "sequence_number": self._seq, **data}
        self._seq += 1
        return ev

    def response_object(self) -> dict[str, Any]:
        r = self.req
        return {
            "id": self.id,
            "object": "response",
            "created_at": self.created_at,
            "status": self.status,
            "error": self.error,
            "incomplete_details": self.incomplete_details,
            "instructions": r.instructions,
            "max_output_tokens": r.max_output_tokens,
            "model": r.model,
            "output": [dict(i) for i in self.output],
            "parallel_tool_calls": r.parallel_tool_calls
            if r.parallel_tool_calls is not None
            else True,
            "previous_response_id": None,
            "store": False,
            "temperature": r.temperature,
            "top_p": r.top_p,
            "text": r.text or {"format": {"type": "text"}},
            "tool_choice": r.tool_choice or "auto",
            "tools": r.tools or [],
            "metadata": r.metadata or {},
            "user": r.user,
            "usage": self.usage.to_responses() if self.status != "in_progress" else None,
        }

    def _add_item(self, item: dict[str, Any]) -> int:
        self.output.append(item)
        return len(self.output) - 1

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        started = time.monotonic()
        yield self._event("response.created", response=self.response_object())
        yield self._event("response.in_progress", response=self.response_object())
        final_status = "completed"
        try:
            for item in self._pending_list_items:
                idx = self._add_item(item)
                yield self._event("response.output_item.added", output_index=idx, item=item)
                yield self._event(
                    "response.mcp_list_tools.in_progress", item_id=item["id"], output_index=idx
                )
                yield self._event(
                    "response.mcp_list_tools.completed", item_id=item["id"], output_index=idx
                )
                yield self._event("response.output_item.done", output_index=idx, item=item)

            max_iter = max(1, self.max_tool_iterations) if self._mcp_map else 1
            for iteration in range(max_iter):
                turn = _Turn()
                payload = build_chat_payload(
                    self.req, self.route.model.upstream_name, self._messages, self._tools
                )
                async for ev in self._stream_turn(payload, turn):
                    yield ev

                if turn.finish_reason == "length":
                    final_status = "incomplete"
                    self.incomplete_details = {"reason": "max_output_tokens"}
                    break
                calls = [turn.tool_calls[i] for i in sorted(turn.tool_calls)]
                mcp_calls = [c for c in calls if c.kind == "mcp"]
                if not mcp_calls:
                    break
                self._messages.append(
                    {
                        "role": "assistant",
                        "content": turn.text or None,
                        "tool_calls": [
                            {
                                "id": c.call_id,
                                "type": "function",
                                "function": {"name": c.name, "arguments": c.arguments or "{}"},
                            }
                            for c in calls
                        ],
                    }
                )
                for call in mcp_calls:
                    async for ev in self._execute_mcp(call):
                        yield ev
                if any(c.kind == "client" for c in calls):
                    # The client must supply function_call_output before the model continues.
                    break
                if iteration == max_iter - 1:
                    final_status = "incomplete"
                    self.incomplete_details = {"reason": "max_tool_iterations"}
        except GatewayError as e:
            final_status = "failed"
            self.exception = e
            self.error = {"code": e.code or e.type, "message": e.message}
        except (asyncio.CancelledError, GeneratorExit):
            # Client disconnected mid-stream: still account for tokens already consumed.
            self.status = "cancelled"
            await self._record(started)
            raise
        except Exception as e:
            log.exception("response_failed", response_id=self.id)
            final_status = "failed"
            self.exception = GatewayError(500, "Internal gateway error", "server_error")
            self.error = {"code": "server_error", "message": f"{e.__class__.__name__}"}

        self.status = final_status
        await self._record(started)
        yield self._event(f"response.{final_status}", response=self.response_object())

    async def _record(self, started: float) -> None:
        model = self.route.model
        await self.recorder.record(
            api_key_id=self.principal.key_id,
            model_id=model.id,
            model_name=self.req.model,
            response_id=self.id,
            usage=self.usage,
            tool_calls=self._tool_calls_executed,
            upstream_calls=self._upstream_calls,
            latency_ms=int((time.monotonic() - started) * 1000),
            status=self.status,
            cost=self.usage.cost(model.input_price_per_mtok, model.output_price_per_mtok),
        )

    # ------------------------------------------------------- upstream turn

    async def _stream_turn(
        self, payload: dict[str, Any], turn: _Turn
    ) -> AsyncIterator[dict[str, Any]]:
        msg_item: dict[str, Any] | None = None
        msg_idx = -1
        self._upstream_calls += 1

        async for chunk in self.route.adapter.stream_chat(self.route.backend, payload):
            if chunk.get("usage"):
                turn.usage = _parse_usage(chunk["usage"])
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if content:
                    if msg_item is None:
                        msg_item = {
                            "id": new_id("msg"),
                            "type": "message",
                            "role": "assistant",
                            "status": "in_progress",
                            "content": [],
                        }
                        msg_idx = self._add_item(msg_item)
                        yield self._event(
                            "response.output_item.added", output_index=msg_idx, item=dict(msg_item)
                        )
                        yield self._event(
                            "response.content_part.added",
                            item_id=msg_item["id"],
                            output_index=msg_idx,
                            content_index=0,
                            part={"type": "output_text", "text": "", "annotations": []},
                        )
                    turn.text += content
                    yield self._event(
                        "response.output_text.delta",
                        item_id=msg_item["id"],
                        output_index=msg_idx,
                        content_index=0,
                        delta=content,
                        logprobs=[],
                    )
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    st = turn.tool_calls.get(idx)
                    if st is None:
                        st = turn.tool_calls[idx] = _ToolCallState(
                            call_id=tc.get("id") or new_id("call")
                        )
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        st.name += fn["name"]
                    args_delta = fn.get("arguments") or ""
                    st.arguments += args_delta
                    # Classify once arguments start flowing (the name is complete by then).
                    if st.kind is None and args_delta and st.name:
                        for ev in self._classify(st):
                            yield ev
                    elif st.kind == "client" and args_delta and st.item is not None:
                        yield self._event(
                            "response.function_call_arguments.delta",
                            item_id=st.item["id"],
                            output_index=st.output_index,
                            delta=args_delta,
                        )
                if choice.get("finish_reason"):
                    turn.finish_reason = choice["finish_reason"]

        # Close the text item.
        if msg_item is not None:
            part = {"type": "output_text", "text": turn.text, "annotations": []}
            msg_item["content"] = [part]
            msg_item["status"] = "completed"
            yield self._event(
                "response.output_text.done",
                item_id=msg_item["id"],
                output_index=msg_idx,
                content_index=0,
                text=turn.text,
                logprobs=[],
            )
            yield self._event(
                "response.content_part.done",
                item_id=msg_item["id"],
                output_index=msg_idx,
                content_index=0,
                part=part,
            )
            yield self._event(
                "response.output_item.done", output_index=msg_idx, item=dict(msg_item)
            )

        # Close function-call items (classifying any whose arguments never streamed).
        for i in sorted(turn.tool_calls):
            st = turn.tool_calls[i]
            if st.kind is None:
                for ev in self._classify(st):
                    yield ev
            if st.kind == "client" and st.item is not None:
                st.item["arguments"] = st.arguments or "{}"
                st.item["status"] = "completed"
                yield self._event(
                    "response.function_call_arguments.done",
                    item_id=st.item["id"],
                    output_index=st.output_index,
                    arguments=st.item["arguments"],
                )
                yield self._event(
                    "response.output_item.done", output_index=st.output_index, item=dict(st.item)
                )

        if turn.usage is None:
            completion = turn.text + "".join(c.name + c.arguments for c in turn.tool_calls.values())
            turn.usage = Usage(
                input_tokens=estimate_prompt_tokens(payload["messages"], payload.get("tools")),
                output_tokens=count_text(completion),
                estimated=True,
            )
        self.usage.add(turn.usage)

    def _classify(self, st: _ToolCallState) -> Iterator[dict[str, Any]]:
        if st.name in self._mcp_map:
            st.kind = "mcp"
            return
        st.kind = "client"
        st.item = {
            "id": new_id("fc"),
            "type": "function_call",
            "status": "in_progress",
            "call_id": st.call_id,
            "name": st.name,
            "arguments": "",
        }
        st.output_index = self._add_item(st.item)
        yield self._event(
            "response.output_item.added", output_index=st.output_index, item=dict(st.item)
        )
        if st.arguments:
            yield self._event(
                "response.function_call_arguments.delta",
                item_id=st.item["id"],
                output_index=st.output_index,
                delta=st.arguments,
            )

    # ------------------------------------------------------------ MCP calls

    async def _execute_mcp(self, call: _ToolCallState) -> AsyncIterator[dict[str, Any]]:
        server, tool_name = self._mcp_map[call.name]
        args_text = call.arguments or "{}"
        item: dict[str, Any] = {
            "id": new_id("mcp"),
            "type": "mcp_call",
            "status": "in_progress",
            "server_label": server.label,
            "name": tool_name,
            "arguments": args_text,
            "output": None,
            "error": None,
        }
        idx = self._add_item(item)
        yield self._event("response.output_item.added", output_index=idx, item=dict(item))
        yield self._event(
            "response.mcp_call_arguments.done",
            item_id=item["id"],
            output_index=idx,
            arguments=args_text,
        )
        yield self._event("response.mcp_call.in_progress", item_id=item["id"], output_index=idx)

        self._tool_calls_executed += 1
        try:
            args = json.loads(args_text)
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
        except ValueError as e:
            item["error"] = f"Invalid tool arguments: {e}"
        else:
            try:
                result = await self.mcp.call_tool(server, tool_name, args)
                text = result_to_text(result)
                if result.is_error:
                    item["error"] = text or "Tool reported an error"
                else:
                    item["output"] = text
            except Exception as e:
                log.warning("mcp_call_failed", server=server.label, tool=tool_name, error=str(e))
                item["error"] = f"MCP call failed: {e}"

        failed = item["error"] is not None
        item["status"] = "failed" if failed else "completed"
        yield self._event(
            f"response.mcp_call.{item['status']}", item_id=item["id"], output_index=idx
        )
        yield self._event("response.output_item.done", output_index=idx, item=dict(item))
        self._messages.append(
            {
                "role": "tool",
                "tool_call_id": call.call_id,
                "content": item["output"] if not failed else f"Error: {item['error']}",
            }
        )


def _parse_usage(u: dict[str, Any]) -> Usage:
    details = u.get("prompt_tokens_details") or {}
    return Usage(
        input_tokens=int(u.get("prompt_tokens") or 0),
        output_tokens=int(u.get("completion_tokens") or 0),
        cached_tokens=int(details.get("cached_tokens") or 0),
    )
