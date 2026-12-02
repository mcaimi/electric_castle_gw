"""Pure functions translating between Responses API shapes and Chat Completions shapes."""

import json
from typing import Any

from electric_castle_gw.errors import GatewayError
from electric_castle_gw.schemas.responses import ResponsesRequest


def _bad(msg: str, param: str | None = None) -> GatewayError:
    return GatewayError(400, msg, param=param)


def _content_to_chat(content: Any) -> str | list[dict[str, Any]]:
    """Responses message content -> Chat content."""
    if isinstance(content, str):
        return content
    parts: list[dict[str, Any]] = []
    for part in content or []:
        ptype = part.get("type")
        if ptype in ("input_text", "output_text", "text"):
            parts.append({"type": "text", "text": part.get("text", "")})
        elif ptype == "input_image":
            url = part.get("image_url") or part.get("url")
            if not url:
                raise _bad("input_image requires image_url (file_id is not supported)", "input")
            img: dict[str, Any] = {"url": url}
            if part.get("detail"):
                img["detail"] = part["detail"]
            parts.append({"type": "image_url", "image_url": img})
        elif ptype == "refusal":
            parts.append({"type": "text", "text": part.get("refusal", "")})
        else:
            raise _bad(f"Unsupported content part type '{ptype}'", "input")
    # Collapse pure-text content to a string: maximises compatibility with simple upstreams.
    if all(p["type"] == "text" for p in parts):
        return "".join(p["text"] for p in parts)
    return parts


def input_to_messages(req: ResponsesRequest) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if req.instructions:
        messages.append({"role": "system", "content": req.instructions})
    if isinstance(req.input, str):
        messages.append({"role": "user", "content": req.input})
        return messages

    def last_assistant() -> dict[str, Any]:
        # Consecutive tool calls are grouped into one assistant message (Chat Completions format).
        if messages and messages[-1]["role"] == "assistant":
            return messages[-1]
        msg = {"role": "assistant", "content": None}
        messages.append(msg)
        return msg

    for item in req.input:
        itype = item.get("type", "message" if "role" in item else None)
        if itype == "message":
            role = item.get("role", "user")
            if role == "developer":
                role = "system"
            if role not in ("system", "user", "assistant"):
                raise _bad(f"Unsupported message role '{role}'", "input")
            content = _content_to_chat(item.get("content"))
            if role == "assistant":
                text = (
                    content
                    if isinstance(content, str)
                    else "".join(p.get("text", "") for p in content)
                )
                msg = last_assistant()
                msg["content"] = (msg["content"] or "") + text
            else:
                messages.append({"role": role, "content": content})
        elif itype == "function_call":
            msg = last_assistant()
            msg.setdefault("tool_calls", []).append(
                {
                    "id": item["call_id"],
                    "type": "function",
                    "function": {"name": item["name"], "arguments": item.get("arguments", "{}")},
                }
            )
        elif itype == "function_call_output":
            output = item.get("output", "")
            if not isinstance(output, str):
                output = json.dumps(output)
            messages.append({"role": "tool", "tool_call_id": item["call_id"], "content": output})
        elif itype == "mcp_call":
            # A previously executed server-side MCP call, replayed by the client as context.
            call_id = item.get("id", "mcp_call")
            msg = last_assistant()
            msg.setdefault("tool_calls", []).append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": f"{item['server_label']}__{item['name']}",
                        "arguments": item.get("arguments", "{}"),
                    },
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": item.get("output") or item.get("error") or "",
                }
            )
        elif itype in ("mcp_list_tools", "reasoning"):
            continue  # informational only
        elif itype == "item_reference":
            raise _bad(
                "item_reference requires stored responses, which this gateway does not keep",
                "input",
            )
        else:
            raise _bad(f"Unsupported input item type '{itype}'", "input")
    return messages


def function_tools_to_chat(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out = []
    for t in tools or []:
        ttype = t.get("type")
        if ttype == "function":
            fn = {
                "name": t["name"],
                "parameters": t.get("parameters") or {"type": "object", "properties": {}},
            }
            if t.get("description"):
                fn["description"] = t["description"]
            if t.get("strict") is not None:
                fn["strict"] = t["strict"]
            out.append({"type": "function", "function": fn})
        elif ttype == "mcp":
            continue  # handled by the MCP tool loop
        else:
            raise _bad(f"Tool type '{ttype}' is not supported by this gateway", "tools")
    return out


def tool_choice_to_chat(choice: str | dict[str, Any] | None) -> Any:
    if choice is None or isinstance(choice, str):
        return choice
    if choice.get("type") == "function":
        return {"type": "function", "function": {"name": choice["name"]}}
    if choice.get("type") == "mcp":
        name = choice.get("name")
        if name:
            return {"type": "function", "function": {"name": f"{choice['server_label']}__{name}"}}
        return "required"
    return "auto"


def text_format_to_response_format(text: dict[str, Any] | None) -> dict[str, Any] | None:
    fmt = (text or {}).get("format")
    if not fmt or fmt.get("type") == "text":
        return None
    if fmt.get("type") == "json_object":
        return {"type": "json_object"}
    if fmt.get("type") == "json_schema":
        schema = {"name": fmt.get("name", "response"), "schema": fmt.get("schema", {})}
        if fmt.get("strict") is not None:
            schema["strict"] = fmt["strict"]
        if fmt.get("description"):
            schema["description"] = fmt["description"]
        return {"type": "json_schema", "json_schema": schema}
    raise _bad(f"Unsupported text.format type '{fmt.get('type')}'", "text")


def build_chat_payload(
    req: ResponsesRequest,
    upstream_model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    payload: dict[str, Any] = {"model": upstream_model, "messages": messages}
    if tools:
        payload["tools"] = tools
        if req.tool_choice is not None:
            payload["tool_choice"] = tool_choice_to_chat(req.tool_choice)
        if req.parallel_tool_calls is not None:
            payload["parallel_tool_calls"] = req.parallel_tool_calls
    for src, dst in (
        ("temperature", "temperature"),
        ("top_p", "top_p"),
        ("max_output_tokens", "max_tokens"),
        ("seed", "seed"),
        ("stop", "stop"),
        ("user", "user"),
    ):
        val = getattr(req, src)
        if val is not None:
            payload[dst] = val
    rf = text_format_to_response_format(req.text)
    if rf:
        payload["response_format"] = rf
    return payload
