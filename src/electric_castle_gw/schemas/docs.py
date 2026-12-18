"""Pydantic models that describe gateway responses in the OpenAPI spec.

Public API handlers return pre-built JSON (OpenAI wire format), so these models are attached as
documentation via `responses=`; admin handlers use them as `response_model`."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ------------------------------------------------------------------ errors


class ErrorDetail(BaseModel):
    message: str
    type: str = Field(examples=["invalid_request_error"])
    code: str | None = Field(default=None, examples=["model_not_found"])
    param: str | None = None


class ErrorBody(BaseModel):
    """OpenAI-compatible error envelope, used for every gateway error."""

    error: ErrorDetail


def error_responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    descriptions = {
        400: "Invalid request (bad parameters, unsupported features, unknown MCP server)",
        401: "Missing, invalid, revoked or expired key",
        404: "Not found. For models, also returned when the key isn't granted the model",
        409: "Conflict (duplicate name)",
        429: "Rate limit (`rate_limit_exceeded`) or token quota (`insufficient_quota`) exceeded",
        502: "Upstream inference or MCP server error",
    }
    return {c: {"model": ErrorBody, "description": descriptions[c]} for c in codes}


# ---------------------------------------------------------- Responses API


class OutputText(BaseModel):
    type: Literal["output_text"] = "output_text"
    text: str
    annotations: list[Any] = []


class MessageItem(BaseModel):
    id: str = Field(examples=["msg_abc123"])
    type: Literal["message"] = "message"
    role: Literal["assistant"] = "assistant"
    status: Literal["in_progress", "completed"]
    content: list[OutputText]


class FunctionCallItem(BaseModel):
    """A client-side function call the caller must run, then send back as `function_call_output`."""

    id: str = Field(examples=["fc_abc123"])
    type: Literal["function_call"] = "function_call"
    status: Literal["in_progress", "completed"]
    call_id: str
    name: str
    arguments: str = Field(description="JSON-encoded arguments")


class McpToolInfo(BaseModel):
    name: str
    description: str | None = None
    input_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] | None = None


class McpListToolsItem(BaseModel):
    """Tools made available to the model from one MCP server."""

    id: str = Field(examples=["mcpl_abc123"])
    type: Literal["mcp_list_tools"] = "mcp_list_tools"
    server_label: str
    tools: list[McpToolInfo]
    error: str | None = None


class McpCallItem(BaseModel):
    """A tool call the gateway executed on an MCP server."""

    id: str = Field(examples=["mcp_abc123"])
    type: Literal["mcp_call"] = "mcp_call"
    status: Literal["in_progress", "completed", "failed"]
    server_label: str
    name: str
    arguments: str
    output: str | None = None
    error: str | None = None


OutputItem = Annotated[
    MessageItem | FunctionCallItem | McpListToolsItem | McpCallItem, Field(discriminator="type")
]


class InputTokensDetails(BaseModel):
    cached_tokens: int = 0


class OutputTokensDetails(BaseModel):
    reasoning_tokens: int = 0


class ResponseUsage(BaseModel):
    input_tokens: int
    input_tokens_details: InputTokensDetails
    output_tokens: int
    output_tokens_details: OutputTokensDetails
    total_tokens: int


class ResponseObject(BaseModel):
    """A Responses API `response` object."""

    model_config = ConfigDict(extra="allow")

    id: str = Field(examples=["resp_abc123"])
    object: Literal["response"] = "response"
    created_at: int
    status: Literal["completed", "incomplete", "failed", "in_progress", "cancelled"]
    error: dict[str, Any] | None = None
    incomplete_details: dict[str, Any] | None = Field(
        default=None,
        description="`{reason: max_output_tokens | max_tool_iterations}` when status is incomplete",
    )
    instructions: str | None = None
    max_output_tokens: int | None = None
    model: str = Field(description="Public model name as requested")
    output: list[OutputItem]
    parallel_tool_calls: bool = True
    previous_response_id: None = None
    store: bool = False
    temperature: float | None = None
    top_p: float | None = None
    text: dict[str, Any] | None = None
    tool_choice: str | dict[str, Any] = "auto"
    tools: list[dict[str, Any]] = []
    metadata: dict[str, str] = {}
    user: str | None = None
    usage: ResponseUsage | None = None


SSE_EXAMPLE = (
    "event: response.created\n"
    'data: {"type":"response.created","sequence_number":0,"response":{...}}\n\n'
    "event: response.output_text.delta\n"
    'data: {"type":"response.output_text.delta","sequence_number":4,'
    '"item_id":"msg_...","output_index":0,"content_index":0,"delta":"Hel"}\n\n'
    "event: response.completed\n"
    'data: {"type":"response.completed","sequence_number":9,"response":{...}}\n\n'
)

USAGE_HEADERS = {
    "x-ecg-input-tokens": {
        "description": "Input tokens consumed (non-streaming only)",
        "schema": {"type": "integer"},
    },
    "x-ecg-output-tokens": {
        "description": "Output tokens produced (non-streaming only)",
        "schema": {"type": "integer"},
    },
    "x-ecg-tokens-estimated": {
        "description": "`true` if the upstream didn't report usage and the counts are estimates",
        "schema": {"type": "boolean"},
    },
    "x-ecg-quota-remaining": {
        "description": "Tokens left in the key's quota (only for keys with a quota)",
        "schema": {"type": "integer"},
    },
}


# ---------------------------------------------------------------- models


class ModelObject(BaseModel):
    id: str = Field(examples=["llama-3"])
    object: Literal["model"] = "model"
    created: int
    owned_by: str = Field(description="Name of the backend serving the model")


class ModelList(BaseModel):
    object: Literal["list"] = "list"
    data: list[ModelObject]


# ----------------------------------------------------------------- admin


class BackendOut(BaseModel):
    id: int
    name: str
    kind: str
    base_url: str
    has_api_key: bool
    header_names: list[str] = Field(
        description="Names of extra upstream headers. Values are never returned"
    )
    timeout_seconds: float | None
    enabled: bool
    created_at: datetime


class DiscoverOut(BaseModel):
    upstream_models: list[str]
    published: list[str] = Field(
        description="Public names created by this call (existing ones are skipped)"
    )


class AdminModelOut(BaseModel):
    id: int
    public_name: str
    backend_id: int
    upstream_name: str
    context_window: int | None
    input_price_per_mtok: float | None
    output_price_per_mtok: float | None
    enabled: bool
    created_at: datetime


class McpServerOut(BaseModel):
    id: int
    label: str
    url: str
    description: str | None
    header_names: list[str]
    enabled: bool
    created_at: datetime


class McpGrantOut(BaseModel):
    label: str | None
    allowed_tools: list[str] | None = Field(description="`null` means every tool on the server")


class KeyOut(BaseModel):
    id: int
    name: str
    owner: str | None
    prefix: str = Field(description="First characters of the key, for identification")
    enabled: bool
    allow_all_models: bool
    models: list[str]
    mcp_servers: list[McpGrantOut]
    token_quota: int | None
    tokens_used: int
    rpm_limit: int | None
    expires_at: datetime | None
    created_at: datetime


class KeyCreatedOut(KeyOut):
    key: str = Field(description="The plaintext API key. **Returned only once**, so store it now")


class UsageRow(BaseModel):
    model_config = ConfigDict(extra="allow")

    api_key_id: int | None = None
    model_name: str | None = None
    day: str | None = None
    requests: int
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    tool_calls: int | None
    avg_latency_ms: float
    total_tokens: int
    cost: float = Field(
        description="USD, at the model prices in effect when each request was served."
    )
    unpriced_tokens: int = Field(
        description="Tokens of requests whose model had no price (not included in `cost`)."
    )


class UsageReport(BaseModel):
    group_by: str
    data: list[UsageRow]
