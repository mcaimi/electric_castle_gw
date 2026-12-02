"""Input schemas for admin operations, shared by the admin API and the CLI."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

LABEL_PATTERN = r"^[a-zA-Z0-9-]{1,32}$"  # no underscores: "__" separates label and tool name


class BackendIn(BaseModel):
    name: str
    base_url: str = Field(description="Base URL including /v1, e.g. http://localhost:11434/v1")
    kind: Literal["openai_compat"] = "openai_compat"
    api_key: str | None = None
    headers: dict[str, str] | None = None
    timeout_seconds: float | None = None
    enabled: bool = True


class BackendPatch(BaseModel):
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    headers: dict[str, str] | None = None
    timeout_seconds: float | None = None
    enabled: bool | None = None


class DiscoverIn(BaseModel):
    publish: bool = True
    prefix: str = ""


class ModelIn(BaseModel):
    public_name: str
    backend_id: int
    upstream_name: str
    context_window: int | None = None
    input_price_per_mtok: float | None = None
    output_price_per_mtok: float | None = None
    enabled: bool = True


class ModelPatch(BaseModel):
    public_name: str | None = None
    backend_id: int | None = None
    upstream_name: str | None = None
    context_window: int | None = None
    input_price_per_mtok: float | None = None
    output_price_per_mtok: float | None = None
    enabled: bool | None = None


class McpServerIn(BaseModel):
    label: str = Field(pattern=LABEL_PATTERN)
    url: str
    description: str | None = None
    headers: dict[str, str] | None = None
    enabled: bool = True


class McpServerPatch(BaseModel):
    label: str | None = Field(default=None, pattern=LABEL_PATTERN)
    url: str | None = None
    description: str | None = None
    headers: dict[str, str] | None = None
    enabled: bool | None = None


class McpGrantIn(BaseModel):
    label: str
    allowed_tools: list[str] | None = None  # None = every tool on the server


class KeyIn(BaseModel):
    name: str
    owner: str | None = None
    models: list[str] = Field(
        default_factory=list, description="Public model names this key may use"
    )
    allow_all_models: bool = False
    mcp_servers: list[McpGrantIn] = Field(default_factory=list)
    token_quota: int | None = None
    rpm_limit: int | None = None
    expires_at: datetime | None = None


class KeyPatch(BaseModel):
    name: str | None = None
    owner: str | None = None
    models: list[str] | None = None
    allow_all_models: bool | None = None
    mcp_servers: list[McpGrantIn] | None = None
    token_quota: int | None = None
    rpm_limit: int | None = None
    expires_at: datetime | None = None
    enabled: bool | None = None


UsageGroupBy = Literal["key", "model", "key_model", "day"]
