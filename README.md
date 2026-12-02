# Electric Castle AI Gateway

A self-hosted AI gateway that gives clients one **OpenAI Responses API** endpoint in front of any number of OpenAI-compatible inference servers (vLLM, Ollama, OpenAI, LM Studio, TGI, KServe/OpenShift AI, LiteLLM…). It includes:

- **Unified `/v1/responses`**: streaming and non-streaming, function tools, structured output (`text.format`). Works with the official OpenAI SDKs.
- **API-key auth and token accounting**: every request is metered (upstream-reported usage, with a tokenizer estimate as fallback). Per-key token quotas and requests-per-minute limits.
- **Pluggable backends**: register an endpoint, auto-discover its models, and publish them under public names or aliases. Clients choose a model with the `model` field.
- **Per-key model ACLs**: a key only sees and uses the models it's granted. Other models return `404 model_not_found`.
- **MCP**, in two ways:
  - **Server-side tool execution**: pass `{"type": "mcp", "server_label": "..."}` in `tools`. The gateway runs the tool loop and returns `mcp_list_tools`/`mcp_call` items.
  - **MCP aggregator** at `/mcp` (Streamable HTTP): MCP clients (Claude Code, IDEs, MCP Inspector) connect with a gateway API key and see the tools of every MCP server granted to that key, named `<server>__<tool>`.
- **Separate listeners**: the inference APIs and the admin API are served on different, independently configured addresses.
- **CLI**: `electric-castle-gw` runs the gateway and covers every admin operation.

```
                 public listener (e.g. 0.0.0.0:8000)
client ─────► /v1/responses ─► auth ─► model ACL ─► router ─► adapter ─► upstream /v1/chat/completions
                                 │                    └─► MCP tool loop ─► registered MCP servers
                                 └─► usage ledger / quotas
MCP client ─► /mcp ─► auth ─► tool ACL ─► aggregator ─► registered MCP servers

                 admin listener (e.g. 127.0.0.1:8001)
admin ──────► /admin/* ─► backends · models · keys · MCP servers · usage
operator ───► electric-castle-gw <command>  (same operations, straight to the database)
```

## Quick start

```bash
uv sync
cp gateway.example.toml gateway.toml     # set admin.api_key; adjust [public] / [admin] addresses
uv run electric-castle-gw serve
```

`serve` applies database migrations at startup, then listens on `[public]` (inference) and `[admin]` (management). By default these are `0.0.0.0:8000` and `127.0.0.1:8001`.

### 1. Register a backend and publish its models

```bash
uv run electric-castle-gw backend add ollama --url http://localhost:11434/v1
uv run electric-castle-gw backend discover ollama           # publishes every upstream model
uv run electric-castle-gw model add fast --backend ollama --upstream llama3.2:1b   # an alias
uv run electric-castle-gw model list
```

### 2. Issue an API key scoped to some models

```bash
uv run electric-castle-gw apikey create --name alice -m fast --quota 1000000 --rpm 60
# token:   ecg_...   (shown only once)
```

### 3. Call the Responses API (public listener)

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="ecg_...")
print(client.responses.create(model="fast", input="Hello!").output_text)
```

Non-streaming responses include `x-ecg-input-tokens`, `x-ecg-output-tokens`, `x-ecg-tokens-estimated` and (if the key has a quota) `x-ecg-quota-remaining` headers. Streaming responses report usage in the `response.completed` event.

### 4. MCP

```bash
uv run electric-castle-gw mcp add demo --url http://127.0.0.1:8091/mcp   # -H "Authorization=Bearer ..." for upstream auth
uv run electric-castle-gw mcp tools demo
uv run electric-castle-gw apikey update alice --mcp demo:add             # or --mcp demo for every tool
```

Server-side execution:

```python
client.responses.create(
    model="fast",
    input="What is 40+2?",
    tools=[
        {"type": "mcp", "server_label": "demo", "server_url": "unused", "require_approval": "never"}
    ],
)
```

As an MCP endpoint, for example in Claude Code:

```bash
claude mcp add --transport http gateway http://localhost:8000/mcp --header "Authorization: Bearer ecg_..."
```

`examples/demo_mcp_server.py` is a small MCP server you can use to try this out.

## Configuration

Settings come from `gateway.toml`, found via `--config/-c`, then `$ECG_CONFIG_FILE`, then `./gateway.toml`. Any key can be overridden with an `ECG_`-prefixed environment variable, with `__` between section and key (`ECG_PUBLIC__PORT=9000`, `ECG_ADMIN__API_KEY=...`). See [`gateway.example.toml`](gateway.example.toml) for every option.

| Section | Purpose |
|---|---|
| `data_dir` | Database (SQLite default) and generated `secret.key` |
| `[public]` | Inference listener `host`/`port`, docs on/off |
| `[admin]` | Admin listener `enabled`/`host`/`port`, docs on/off, `api_key` (required when enabled) |
| `[logging]` | `level`, `format` (`json` or `console`) |
| `[database]` | `url` (e.g. `postgresql+asyncpg://…`), `auto_migrate` |
| `[security]` | `encryption_key` for upstream secrets (generated into `data_dir` if empty) |
| `[auth]`, `[upstream]`, `[mcp]` | API-key cache TTL, upstream timeout, MCP tool-loop and cache limits |

## CLI

```
electric-castle-gw [--config FILE] COMMAND
```

| Command | What |
|---|---|
| `serve [--public-host] [--public-port] [--admin-host] [--admin-port] [--no-admin]` | Run the gateway |
| `openapi [--api public\|admin] [-o FILE]` | Print an OpenAPI spec without starting the server |
| `db upgrade [REV]`, `db current` | Apply migrations, show the schema revision |
| `backend add\|list\|update\|discover\|remove` | Inference backends |
| `model add\|list\|enable\|disable\|remove` | Published models and aliases |
| `apikey create\|list\|show\|update\|revoke` | API keys, model and MCP grants, quotas, rate limits, expiry |
| `mcp add\|list\|tools\|remove` | Upstream MCP servers |
| `usage [--group-by key\|model\|key_model\|day] [--key] [--model] [--since] [--until]` | Token usage |
| `version` | Print the version |

Listing commands accept `--json`. Keys can be referenced by id, prefix or full token; backends, models and MCP servers by name or id. Changes made with the CLI reach a running server within `auth.cache_ttl_s` (grants, revocations) and `mcp.tool_cache_ttl_s` (MCP tool lists).

## Admin API (admin listener)

| Resource | Endpoints |
|---|---|
| Backends | `POST/GET /admin/backends`, `GET/PATCH/DELETE /admin/backends/{id}`, `POST /admin/backends/{id}/discover` |
| Models | `POST/GET /admin/models`, `PATCH/DELETE /admin/models/{id}` |
| API keys | `POST/GET /admin/keys`, `GET/PATCH /admin/keys/{id}`, `DELETE /admin/keys/{id}` (revoke) |
| MCP servers | `POST/GET /admin/mcp-servers`, `PATCH/DELETE /admin/mcp-servers/{id}`, `GET /admin/mcp-servers/{id}/tools` |
| Usage | `GET /admin/usage?group_by=key\|model\|key_model\|day&api_key_id=&model=&since=&until=` |

Admin calls authenticate with `Authorization: Bearer <admin.api_key>`. The admin API isn't served on the public listener, and the inference APIs aren't served on the admin listener.

## API documentation

Each listener serves documentation for its own API:

| URL | What |
|---|---|
| `/docs` | Swagger UI. Click **Authorize** and enter an `ecg_...` key (public) or the admin key (admin) |
| `/redoc` | ReDoc reference |
| `/openapi.json` | OpenAPI 3.1 spec, e.g. for client generation or importing into Postman/Insomnia |

Turn them off per listener with `[public] openapi_enabled = false` or `[admin] openapi_enabled = false`. `electric-castle-gw openapi --api public|admin` prints either spec offline.

## Behaviour notes

- **Stateless**: `previous_response_id` isn't supported (returns 400). Send the full conversation in `input`; earlier `mcp_call` items can be replayed as input.
- **MCP approvals**: only `require_approval: "never"` is accepted. `server_url` in an `mcp` tool is ignored: a tool can only reach servers registered by an administrator, matched by `server_label`.
- **Token counts**: the upstream is asked for usage (`stream_options.include_usage`). If it sends none, tokens are estimated with `tiktoken` (or about 4 characters per token offline) and flagged `estimated`.
- **Secrets**: API keys are stored as SHA-256 hashes. Upstream credentials are encrypted with Fernet (`security.encryption_key`, or `data_dir/secret.key`).
- **Limits and caches** (auth cache, token ledger, RPM limiter) are held in each gateway process.

## Development

```bash
uv run pytest
uv run ruff check && uv run ruff format --check
uv run mypy
uv run alembic revision --autogenerate -m "describe change"   # after changing db/models.py
```

## License

This project is released under the GPLv3 license
