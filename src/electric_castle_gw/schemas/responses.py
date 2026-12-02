"""Subset of the OpenAI Responses API request schema accepted by the gateway.

Unknown fields are accepted and ignored so that newer SDKs keep working."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class McpToolSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["mcp"]
    server_label: str
    allowed_tools: list[str] | dict[str, Any] | None = None
    require_approval: str | dict[str, Any] | None = "never"


class ResponsesRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = Field(
        description="Public model name. Must be granted to the API key (see `GET /v1/models`)"
    )
    input: str | list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "A user prompt string, or a list of input items: `message` (roles "
            "user/assistant/system/developer; content parts `input_text`, `input_image` with "
            "`image_url`), `function_call`, `function_call_output`, and earlier `mcp_call` items "
            "replayed as context"
        ),
    )
    instructions: str | None = Field(default=None, description="System prompt")
    tools: list[dict[str, Any]] | None = Field(
        default=None,
        description=(
            "Function tools `{type: function, name, description, parameters, strict}` and/or "
            "MCP tools `{type: mcp, server_label, allowed_tools, require_approval: never}`. MCP "
            "tools are executed by the gateway; `server_label` must name an MCP server "
            "registered by an admin and granted to the key (`server_url` is ignored)"
        ),
    )
    tool_choice: str | dict[str, Any] | None = Field(
        default=None, description="`auto`, `none`, `required` or a specific tool"
    )
    parallel_tool_calls: bool | None = None
    temperature: float | None = None
    top_p: float | None = None
    max_output_tokens: int | None = Field(default=None, description="Sent upstream as `max_tokens`")
    stream: bool = Field(default=False, description="Stream Responses API events over SSE")
    store: bool | None = Field(
        default=None, description="Accepted for compatibility; responses are never stored"
    )
    metadata: dict[str, str] | None = None
    previous_response_id: str | None = Field(
        default=None,
        description="**Not supported** (400): the gateway is stateless; send the full conversation",
    )
    text: dict[str, Any] | None = Field(
        default=None,
        description="Output format: `{format: {type: text | json_object | json_schema, ...}}`",
    )
    user: str | None = None
    seed: int | None = None
    stop: str | list[str] | None = None
