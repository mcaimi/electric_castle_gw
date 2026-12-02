"""OpenAPI spec customisation per listener: metadata, tag docs, OpenAI-style errors, /mcp."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

ApiKind = Literal["public", "admin"]

PUBLIC_DESCRIPTION = """
Self-hosted AI gateway with one **OpenAI Responses API** endpoint in front of any OpenAI-compatible
inference server (vLLM, Ollama, OpenAI, LM Studio, TGI, KServe…).

### Authentication
A gateway API key (`ecg_...`) as `Authorization: Bearer <key>` or `x-api-key: <key>`. Each key can
only see and use the models and MCP servers it has been granted. Keys are issued by an
administrator (admin API or `electric-castle-gw apikey create`).

### Errors
Every error uses the OpenAI envelope: `{"error": {"message", "type", "code", "param"}}`.

### Using an OpenAI SDK
```python
from openai import OpenAI
client = OpenAI(base_url="https://<gateway>/v1", api_key="ecg_...")
client.responses.create(model="llama-3", input="Hello!")
```
"""

ADMIN_DESCRIPTION = """
Administration API of the Electric Castle AI gateway, served on its own listener.

Manage inference backends, published models, API keys (model and MCP grants, quotas, rate limits),
upstream MCP servers, and read token usage. Every operation is also available from the
`electric-castle-gw` CLI.

### Authentication
The admin key (`admin.api_key` in `gateway.toml`) as `Authorization: Bearer <key>`.

### Errors
Every error uses the OpenAI envelope: `{"error": {"message", "type", "code", "param"}}`.
"""

TAGS = [
    {"name": "Responses", "description": "Generate model output (OpenAI Responses API)."},
    {"name": "Models", "description": "Models available to the calling API key."},
    {"name": "MCP", "description": "The gateway's aggregated Model Context Protocol endpoint."},
    {"name": "Admin: Backends", "description": "Upstream OpenAI-compatible inference endpoints."},
    {
        "name": "Admin: Models",
        "description": "Models published by the gateway, mapped to backend model names.",
    },
    {
        "name": "Admin: API keys",
        "description": "Issue and revoke keys, grant models and MCP servers, set limits.",
    },
    {"name": "Admin: MCP servers", "description": "Upstream MCP servers (Streamable HTTP)."},
    {"name": "Admin: Usage", "description": "Token usage reports."},
    {"name": "Ops", "description": "Health checks."},
]

MCP_PATH: dict[str, Any] = {
    "post": {
        "tags": ["MCP"],
        "summary": "MCP endpoint (Streamable HTTP, JSON-RPC 2.0)",
        "description": (
            "A Model Context Protocol server that combines the tools of every MCP server "
            "granted to the calling API key. Tools are named `<server_label>__<tool>`; calls "
            "are checked against the key's grants and forwarded to the upstream server.\n\n"
            "Point an MCP client at this URL instead of calling it by hand, e.g.:\n\n"
            "```\nclaude mcp add --transport http gateway https://<gateway>/mcp "
            '--header "Authorization: Bearer ecg_..."\n```\n\n'
            "Runs in stateless mode with JSON responses. Supported methods: `initialize`, "
            "`tools/list`, `tools/call`, `ping`."
        ),
        "operationId": "mcp_endpoint",
        "security": [{"ApiKey": []}, {"ApiKeyHeader": []}],
        "parameters": [
            {
                "name": "accept",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "default": "application/json, text/event-stream"},
            }
        ],
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/JsonRpcRequest"},
                    "examples": {
                        "list": {
                            "summary": "List tools",
                            "value": {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                        },
                        "call": {
                            "summary": "Call a tool",
                            "value": {
                                "jsonrpc": "2.0",
                                "id": 2,
                                "method": "tools/call",
                                "params": {"name": "demo__add", "arguments": {"a": 40, "b": 2}},
                            },
                        },
                    },
                }
            },
        },
        "responses": {
            "200": {
                "description": "JSON-RPC response",
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/JsonRpcResponse"}}
                },
            },
            "401": {
                "description": "Missing or invalid API key",
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/ErrorBody"}}
                },
            },
        },
    }
}

JSONRPC_SCHEMAS = {
    "JsonRpcRequest": {
        "type": "object",
        "required": ["jsonrpc", "method"],
        "properties": {
            "jsonrpc": {"type": "string", "const": "2.0"},
            "id": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "method": {"type": "string", "examples": ["tools/list", "tools/call"]},
            "params": {"type": "object"},
        },
    },
    "JsonRpcResponse": {
        "type": "object",
        "properties": {
            "jsonrpc": {"type": "string", "const": "2.0"},
            "id": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "result": {"type": "object"},
            "error": {
                "type": "object",
                "properties": {
                    "code": {"type": "integer"},
                    "message": {"type": "string"},
                    "data": {},
                },
            },
        },
    },
}


def install_openapi(app: FastAPI, kind: ApiKind) -> None:
    def custom_openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        spec = get_openapi(
            title=app.title,
            version=app.version,
            description=PUBLIC_DESCRIPTION if kind == "public" else ADMIN_DESCRIPTION,
            routes=app.routes,
            tags=[
                t
                for t in TAGS
                if (t["name"].startswith("Admin")) == (kind == "admin") or t["name"] == "Ops"
            ],
            license_info=app.license_info,
        )
        schemas = spec.setdefault("components", {}).setdefault("schemas", {})
        # The gateway returns 400 + OpenAI envelope on validation errors, not FastAPI's 422.
        for path in spec["paths"].values():
            for op in path.values():
                responses = op.get("responses", {})
                if responses.pop("422", None) is not None and "400" not in responses:
                    responses["400"] = {
                        "description": "Invalid request",
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/ErrorBody"}
                            }
                        },
                    }
        schemas.pop("HTTPValidationError", None)
        schemas.pop("ValidationError", None)
        if kind == "public":
            schemas.update(JSONRPC_SCHEMAS)
            spec["paths"]["/mcp"] = MCP_PATH
        app.openapi_schema = spec
        return spec

    app.openapi = custom_openapi  # type: ignore[method-assign]
