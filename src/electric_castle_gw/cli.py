"""Command-line interface."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import typer
from pydantic import BaseModel, ValidationError

from electric_castle_gw import __version__
from electric_castle_gw.config import ConfigError, Settings, load_settings
from electric_castle_gw.logging import configure_logging

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from electric_castle_gw.runtime import Runtime

app = typer.Typer(
    name="electric-castle-gw",
    help="AI gateway: unified Responses API in front of OpenAI-compatible inference servers.",
    no_args_is_help=True,
    add_completion=False,
)
db_app = typer.Typer(help="Database schema management.", no_args_is_help=True)
app.add_typer(db_app, name="db")
apikey_app = typer.Typer(help="API key management.", no_args_is_help=True)
app.add_typer(apikey_app, name="apikey")
backend_app = typer.Typer(help="Inference backend management.", no_args_is_help=True)
app.add_typer(backend_app, name="backend")
model_app = typer.Typer(help="Published model management.", no_args_is_help=True)
app.add_typer(model_app, name="model")
mcp_app = typer.Typer(help="Upstream MCP server management.", no_args_is_help=True)
app.add_typer(mcp_app, name="mcp")

JsonOpt = Annotated[bool, typer.Option("--json", help="Print JSON.")]
HeaderOpt = Annotated[
    list[str] | None, typer.Option("--header", "-H", help="Extra header K=V (repeatable).")
]


@app.callback()
def _root(
    ctx: typer.Context,
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="TOML configuration file (default: $ECG_CONFIG_FILE or ./gateway.toml).",
        ),
    ] = None,
) -> None:
    ctx.obj = config


def _settings(ctx: typer.Context) -> Settings:
    try:
        return load_settings(ctx.obj)
    except (ConfigError, ValidationError) as exc:
        typer.echo(f"error: invalid configuration: {exc}", err=True)
        raise typer.Exit(code=2) from exc


def _fail(message: str, code: int = 1) -> typer.Exit:
    typer.echo(f"error: {message}", err=True)
    return typer.Exit(code=code)


def _run[T](settings: Settings, fn: Callable[[Runtime, AsyncSession], Awaitable[T]]) -> T:
    """Migrate, then run ``fn`` with a started runtime and a session."""
    from electric_castle_gw.errors import GatewayError
    from electric_castle_gw.runtime import Runtime, SchemaOutdatedError

    configure_logging("warning", "console")

    async def runner() -> T:
        runtime = Runtime(settings)
        async with runtime.started(serve_mcp=False), runtime.sessions() as session:
            return await fn(runtime, session)

    try:
        return asyncio.run(runner())
    except GatewayError as exc:
        raise _fail(exc.message) from exc
    except SchemaOutdatedError as exc:
        raise _fail(str(exc)) from exc


def _echo_json(value: Any) -> None:
    def default(o: Any) -> Any:
        if isinstance(o, BaseModel):
            return o.model_dump(mode="json")
        if isinstance(o, datetime):
            return o.isoformat()
        raise TypeError(type(o).__name__)

    typer.echo(json.dumps(value, indent=2, default=default))


def _parse_headers(values: list[str] | None) -> dict[str, str] | None:
    if not values:
        return None
    headers: dict[str, str] = {}
    for item in values:
        key, sep, val = item.partition("=")
        if not sep or not key.strip():
            raise _fail(f"invalid header {item!r}; expected K=V", code=2)
        headers[key.strip()] = val.strip()
    return headers


def _parse_mcp_grants(values: list[str] | None) -> list[Any] | None:
    from electric_castle_gw.schemas.admin import McpGrantIn

    if values is None:
        return None
    grants = []
    for item in values:
        label, sep, tools = item.partition(":")
        allowed = [t.strip() for t in tools.split(",") if t.strip()] if sep else None
        grants.append(McpGrantIn(label=label, allowed_tools=allowed))
    return grants


def _table(rows: list[tuple[str, ...]], header: tuple[str, ...]) -> None:
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
    for r in [header, *rows]:
        typer.echo("  ".join(str(c).ljust(w) for c, w in zip(r, widths, strict=True)).rstrip())


# ------------------------------------------------------------------ server


@app.command()
def serve(
    ctx: typer.Context,
    public_host: Annotated[str | None, typer.Option(help="Inference API bind address.")] = None,
    public_port: Annotated[int | None, typer.Option(help="Inference API bind port.")] = None,
    admin_host: Annotated[str | None, typer.Option(help="Admin API bind address.")] = None,
    admin_port: Annotated[int | None, typer.Option(help="Admin API bind port.")] = None,
    no_admin: Annotated[
        bool, typer.Option("--no-admin", help="Do not start the admin API.")
    ] = False,
) -> None:
    """Run the gateway: inference API and admin API on separate listeners."""
    from electric_castle_gw.runtime import SchemaOutdatedError
    from electric_castle_gw.server import serve as run_server

    settings = _settings(ctx)
    public = {k: v for k, v in {"host": public_host, "port": public_port}.items() if v is not None}
    admin: dict[str, Any] = {
        k: v for k, v in {"host": admin_host, "port": admin_port}.items() if v is not None
    }
    if no_admin:
        admin["enabled"] = False
    try:
        settings = settings.model_copy(
            update={
                "public": settings.public.model_validate(
                    {**settings.public.model_dump(), **public}
                ),
                "admin": settings.admin.model_validate({**settings.admin.model_dump(), **admin}),
            }
        )
        settings = Settings.model_validate(settings.model_dump())
    except (ValidationError, ValueError) as exc:
        raise _fail(f"invalid configuration: {exc}", code=2) from exc

    configure_logging(settings.logging.level, settings.logging.format)
    try:
        code = asyncio.run(run_server(settings))
    except SchemaOutdatedError as exc:
        raise _fail(str(exc)) from exc
    raise typer.Exit(code=code)


@app.command()
def openapi(
    ctx: typer.Context,
    api: Annotated[
        Literal["public", "admin"], typer.Option(help="Which listener's API to describe.")
    ] = "public",
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write to file instead of stdout.")
    ] = None,
) -> None:
    """Print the OpenAPI schema without starting the server."""
    from electric_castle_gw.apps import create_admin_app, create_public_app
    from electric_castle_gw.runtime import Runtime

    runtime = Runtime(_settings(ctx))
    factory = create_public_app if api == "public" else create_admin_app
    text = json.dumps(factory(runtime).openapi(), indent=2, sort_keys=True) + "\n"
    if output is None:
        typer.echo(text, nl=False)
    else:
        output.write_text(text)


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


# ---------------------------------------------------------------------- db


@db_app.command("upgrade")
def db_upgrade(
    ctx: typer.Context,
    revision: Annotated[str, typer.Argument(help="Target revision.")] = "head",
) -> None:
    """Apply database migrations."""
    from electric_castle_gw.db import migrate

    settings = _settings(ctx)
    configure_logging(settings.logging.level, "console")
    migrate.upgrade(settings.database_url, revision)
    typer.echo(
        f"database at revision {asyncio.run(migrate.current_revision(settings.database_url))}"
    )


@db_app.command("current")
def db_current(ctx: typer.Context) -> None:
    """Show the current database revision."""
    from electric_castle_gw.db import migrate

    settings = _settings(ctx)
    current = asyncio.run(migrate.current_revision(settings.database_url))
    typer.echo(f"current: {current or '<none>'}  head: {migrate.head_revision()}")


# ---------------------------------------------------------------- API keys


def _key_fields(k: Any) -> list[tuple[str, str]]:
    grants = ", ".join(
        f"{g.label}" + (f":{','.join(g.allowed_tools)}" if g.allowed_tools is not None else "")
        for g in k.mcp_servers
    )
    quota = f"{k.tokens_used}/{k.token_quota}" if k.token_quota is not None else f"{k.tokens_used}"
    return [
        ("id", str(k.id)),
        ("name", k.name),
        ("owner", k.owner or "-"),
        ("prefix", k.prefix),
        ("state", "active" if k.enabled else "revoked"),
        ("models", "*" if k.allow_all_models else (", ".join(k.models) or "-")),
        ("mcp", grants or "-"),
        ("tokens", quota),
        ("rpm", str(k.rpm_limit) if k.rpm_limit else "-"),
        ("expires", k.expires_at.isoformat() if k.expires_at else "-"),
    ]


def _echo_fields(fields: list[tuple[str, str]]) -> None:
    width = max(len(k) for k, _ in fields) + 2
    for k, v in fields:
        typer.echo(f"{k + ':':<{width}}{v}")


@apikey_app.command("create")
def apikey_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Option(help="Label for the key.")],
    model: Annotated[
        list[str] | None, typer.Option("--model", "-m", help="Granted model (repeatable).")
    ] = None,
    all_models: Annotated[bool, typer.Option("--all-models", help="Grant every model.")] = False,
    mcp: Annotated[
        list[str] | None,
        typer.Option("--mcp", help="Granted MCP server, LABEL or LABEL:tool1,tool2 (repeatable)."),
    ] = None,
    quota: Annotated[int | None, typer.Option(help="Lifetime token quota.")] = None,
    rpm: Annotated[int | None, typer.Option(help="Requests per minute limit.")] = None,
    expires: Annotated[
        datetime | None, typer.Option(help="Expiry (ISO 8601, UTC if no offset).")
    ] = None,
    owner: Annotated[str | None, typer.Option(help="Owner (free text).")] = None,
) -> None:
    """Create an API key and print its token (shown only once)."""
    from electric_castle_gw.schemas.admin import KeyIn
    from electric_castle_gw.services import keys

    body = KeyIn(
        name=name,
        owner=owner,
        models=model or [],
        allow_all_models=all_models,
        mcp_servers=_parse_mcp_grants(mcp) or [],
        token_quota=quota,
        rpm_limit=rpm,
        expires_at=_aware(expires),
    )

    async def create(rt: Runtime, session: AsyncSession) -> tuple[Any, str]:
        k, token = await keys.create(session, body)
        return await keys.to_out(session, k), token

    out, token = _run(_settings(ctx), create)
    _echo_fields([*_key_fields(out), ("token", token)])
    typer.echo("Store the token now; it cannot be shown again.", err=True)


@apikey_app.command("list")
def apikey_list(ctx: typer.Context, as_json: JsonOpt = False) -> None:
    """List API keys."""
    from electric_castle_gw.services import keys

    async def fetch(rt: Runtime, session: AsyncSession) -> list[Any]:
        return [await keys.to_out(session, k) for k in await keys.list_all(session)]

    rows = _run(_settings(ctx), fetch)
    if as_json:
        _echo_json(rows)
    elif not rows:
        typer.echo("no API keys")
    else:
        _table(
            [
                (
                    str(k.id),
                    k.prefix,
                    "active" if k.enabled else "revoked",
                    "*" if k.allow_all_models else ",".join(k.models) or "-",
                    str(k.tokens_used),
                    k.name,
                )
                for k in rows
            ],
            ("ID", "PREFIX", "STATE", "MODELS", "TOKENS", "NAME"),
        )


@apikey_app.command("show")
def apikey_show(
    ctx: typer.Context,
    key: Annotated[str, typer.Argument(help="Key id, prefix or token.")],
    as_json: JsonOpt = False,
) -> None:
    """Show an API key's grants and limits."""
    from electric_castle_gw.services import keys

    async def fetch(rt: Runtime, session: AsyncSession) -> Any:
        return await keys.to_out(session, await keys.resolve(session, key))

    out = _run(_settings(ctx), fetch)
    if as_json:
        _echo_json(out)
    else:
        _echo_fields(_key_fields(out))


@apikey_app.command("update")
def apikey_update(
    ctx: typer.Context,
    key: Annotated[str, typer.Argument(help="Key id, prefix or token.")],
    name: Annotated[str | None, typer.Option(help="New label.")] = None,
    model: Annotated[
        list[str] | None,
        typer.Option("--model", "-m", help="Replace granted models (repeatable)."),
    ] = None,
    all_models: Annotated[
        bool | None, typer.Option("--all-models/--no-all-models", help="Grant every model.")
    ] = None,
    mcp: Annotated[
        list[str] | None,
        typer.Option("--mcp", help="Replace MCP grants, LABEL or LABEL:tool1,tool2 (repeatable)."),
    ] = None,
    clear_mcp: Annotated[bool, typer.Option("--clear-mcp", help="Remove all MCP grants.")] = False,
    quota: Annotated[int | None, typer.Option(help="Lifetime token quota.")] = None,
    no_quota: Annotated[bool, typer.Option("--no-quota", help="Remove the quota.")] = False,
    rpm: Annotated[int | None, typer.Option(help="Requests per minute limit.")] = None,
    no_rpm: Annotated[bool, typer.Option("--no-rpm", help="Remove the rate limit.")] = False,
    expires: Annotated[datetime | None, typer.Option(help="Expiry (ISO 8601).")] = None,
    no_expiry: Annotated[bool, typer.Option("--no-expiry", help="Remove the expiry.")] = False,
    enabled: Annotated[
        bool | None, typer.Option("--enable/--disable", help="Enable or disable the key.")
    ] = None,
) -> None:
    """Change an API key's grants and limits."""
    from electric_castle_gw.schemas.admin import KeyPatch
    from electric_castle_gw.services import keys

    changes: dict[str, Any] = {}
    for field, value in (
        ("name", name),
        ("models", model),
        ("allow_all_models", all_models),
        ("token_quota", quota),
        ("rpm_limit", rpm),
        ("expires_at", _aware(expires)),
        ("enabled", enabled),
    ):
        if value is not None:
            changes[field] = value
    if mcp is not None or clear_mcp:
        changes["mcp_servers"] = _parse_mcp_grants(mcp) or []
    for flag, field in (
        (no_quota, "token_quota"),
        (no_rpm, "rpm_limit"),
        (no_expiry, "expires_at"),
    ):
        if flag:
            changes[field] = None
    if not changes:
        raise _fail("nothing to update", code=2)
    patch = KeyPatch(**changes)

    async def apply(rt: Runtime, session: AsyncSession) -> Any:
        k = await keys.update(session, await keys.resolve(session, key), patch)
        return await keys.to_out(session, k)

    _echo_fields(_key_fields(_run(_settings(ctx), apply)))


@apikey_app.command("revoke")
def apikey_revoke(
    ctx: typer.Context,
    key: Annotated[str, typer.Argument(help="Key id, prefix or token.")],
) -> None:
    """Revoke an API key."""
    from electric_castle_gw.services import keys

    async def revoke(rt: Runtime, session: AsyncSession) -> None:
        await keys.revoke(session, await keys.resolve(session, key))

    _run(_settings(ctx), revoke)
    typer.echo("revoked")


# ---------------------------------------------------------------- backends


@backend_app.command("add")
def backend_add(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Backend name.")],
    url: Annotated[str, typer.Option(help="Base URL including /v1.")],
    api_key: Annotated[str | None, typer.Option(help="Upstream API key.")] = None,
    header: HeaderOpt = None,
    timeout: Annotated[float | None, typer.Option(help="Request timeout in seconds.")] = None,
) -> None:
    """Register an OpenAI-compatible inference backend."""
    from electric_castle_gw.schemas.admin import BackendIn
    from electric_castle_gw.services import backends

    body = BackendIn(
        name=name,
        base_url=url,
        api_key=api_key,
        headers=_parse_headers(header),
        timeout_seconds=timeout,
    )

    async def create(rt: Runtime, session: AsyncSession) -> Any:
        return backends.to_out(rt.cipher, await backends.create(session, rt.cipher, body))

    out = _run(_settings(ctx), create)
    typer.echo(f"backend {out.name} added (id {out.id})")


@backend_app.command("list")
def backend_list(ctx: typer.Context, as_json: JsonOpt = False) -> None:
    """List backends."""
    from electric_castle_gw.services import backends

    async def fetch(rt: Runtime, session: AsyncSession) -> list[Any]:
        return [backends.to_out(rt.cipher, b) for b in await backends.list_all(session)]

    rows = _run(_settings(ctx), fetch)
    if as_json:
        _echo_json(rows)
    elif not rows:
        typer.echo("no backends")
    else:
        _table(
            [
                (
                    str(b.id),
                    b.name,
                    "enabled" if b.enabled else "disabled",
                    "yes" if b.has_api_key else "no",
                    b.base_url,
                )
                for b in rows
            ],
            ("ID", "NAME", "STATE", "KEY", "URL"),
        )


@backend_app.command("update")
def backend_update(
    ctx: typer.Context,
    backend: Annotated[str, typer.Argument(help="Backend name or id.")],
    rename: Annotated[str | None, typer.Option(help="New name.")] = None,
    url: Annotated[str | None, typer.Option(help="Base URL including /v1.")] = None,
    api_key: Annotated[str | None, typer.Option(help="Upstream API key.")] = None,
    no_api_key: Annotated[bool, typer.Option("--no-api-key", help="Remove the API key.")] = False,
    header: HeaderOpt = None,
    timeout: Annotated[float | None, typer.Option(help="Request timeout in seconds.")] = None,
    enabled: Annotated[bool | None, typer.Option("--enable/--disable")] = None,
) -> None:
    """Change a backend."""
    from electric_castle_gw.schemas.admin import BackendPatch
    from electric_castle_gw.services import backends

    changes: dict[str, Any] = {
        k: v
        for k, v in {
            "name": rename,
            "base_url": url,
            "api_key": api_key,
            "headers": _parse_headers(header),
            "timeout_seconds": timeout,
            "enabled": enabled,
        }.items()
        if v is not None
    }
    if no_api_key:
        changes["api_key"] = None
    if not changes:
        raise _fail("nothing to update", code=2)
    patch = BackendPatch(**changes)

    async def apply(rt: Runtime, session: AsyncSession) -> Any:
        b = await backends.resolve(session, backend)
        return backends.to_out(rt.cipher, await backends.update(session, rt.cipher, b, patch))

    out = _run(_settings(ctx), apply)
    typer.echo(f"backend {out.name} updated")


@backend_app.command("discover")
def backend_discover(
    ctx: typer.Context,
    backend: Annotated[str, typer.Argument(help="Backend name or id.")],
    prefix: Annotated[str, typer.Option(help="Prefix for published model names.")] = "",
    publish: Annotated[
        bool, typer.Option("--publish/--no-publish", help="Publish discovered models.")
    ] = True,
) -> None:
    """List the backend's upstream models and publish them."""
    from electric_castle_gw.services import backends

    async def run(rt: Runtime, session: AsyncSession) -> Any:
        b = await backends.resolve(session, backend)
        return await backends.discover(
            session, rt.adapters[b.kind], b, publish=publish, prefix=prefix
        )

    out = _run(_settings(ctx), run)
    published = set(out.published)
    if not out.upstream_models:
        typer.echo("no upstream models")
    for uid in out.upstream_models:
        mark = "published" if prefix + uid in published else ""
        typer.echo(f"{uid:<48}{mark}".rstrip())


@backend_app.command("remove")
def backend_remove(
    ctx: typer.Context,
    backend: Annotated[str, typer.Argument(help="Backend name or id.")],
) -> None:
    """Delete a backend and the models it serves."""
    from electric_castle_gw.services import backends

    async def run(rt: Runtime, session: AsyncSession) -> None:
        await backends.delete(session, await backends.resolve(session, backend))

    _run(_settings(ctx), run)
    typer.echo("removed")


# ------------------------------------------------------------------ models


@model_app.command("add")
def model_add(
    ctx: typer.Context,
    public_name: Annotated[str, typer.Argument(help="Name clients send as `model`.")],
    backend: Annotated[str, typer.Option(help="Backend name or id.")],
    upstream: Annotated[
        str | None, typer.Option(help="Model id on the backend (default: the public name).")
    ] = None,
    context_window: Annotated[int | None, typer.Option(help="Context window in tokens.")] = None,
) -> None:
    """Publish a model (or an alias for an upstream model)."""
    from electric_castle_gw.schemas.admin import ModelIn
    from electric_castle_gw.services import backends, models

    async def run(rt: Runtime, session: AsyncSession) -> Any:
        b = await backends.resolve(session, backend)
        body = ModelIn(
            public_name=public_name,
            backend_id=b.id,
            upstream_name=upstream or public_name,
            context_window=context_window,
        )
        return models.to_out(await models.create(session, body))

    out = _run(_settings(ctx), run)
    typer.echo(f"model {out.public_name} -> {out.upstream_name} added (id {out.id})")


@model_app.command("list")
def model_list(ctx: typer.Context, as_json: JsonOpt = False) -> None:
    """List published models."""
    from electric_castle_gw.services import backends, models

    async def fetch(rt: Runtime, session: AsyncSession) -> tuple[list[Any], dict[int, str]]:
        names = {b.id: b.name for b in await backends.list_all(session)}
        return [models.to_out(m) for m in await models.list_all(session)], names

    rows, names = _run(_settings(ctx), fetch)
    if as_json:
        _echo_json(rows)
    elif not rows:
        typer.echo("no models")
    else:
        _table(
            [
                (
                    str(m.id),
                    m.public_name,
                    "enabled" if m.enabled else "disabled",
                    names.get(m.backend_id, "?"),
                    m.upstream_name,
                )
                for m in rows
            ],
            ("ID", "NAME", "STATE", "BACKEND", "UPSTREAM"),
        )


def _set_model_enabled(ctx: typer.Context, ref: str, enabled: bool) -> None:
    from electric_castle_gw.schemas.admin import ModelPatch
    from electric_castle_gw.services import models

    async def run(rt: Runtime, session: AsyncSession) -> None:
        await models.update(
            session, await models.resolve(session, ref), ModelPatch(enabled=enabled)
        )

    _run(_settings(ctx), run)
    typer.echo("enabled" if enabled else "disabled")


@model_app.command("enable")
def model_enable(
    ctx: typer.Context, model: Annotated[str, typer.Argument(help="Public name or id.")]
) -> None:
    """Enable a model."""
    _set_model_enabled(ctx, model, True)


@model_app.command("disable")
def model_disable(
    ctx: typer.Context, model: Annotated[str, typer.Argument(help="Public name or id.")]
) -> None:
    """Disable a model (requests for it return model_not_found)."""
    _set_model_enabled(ctx, model, False)


@model_app.command("remove")
def model_remove(
    ctx: typer.Context, model: Annotated[str, typer.Argument(help="Public name or id.")]
) -> None:
    """Delete a model."""
    from electric_castle_gw.services import models

    async def run(rt: Runtime, session: AsyncSession) -> None:
        await models.delete(session, await models.resolve(session, model))

    _run(_settings(ctx), run)
    typer.echo("removed")


# ------------------------------------------------------------- MCP servers


@mcp_app.command("add")
def mcp_add(
    ctx: typer.Context,
    label: Annotated[str, typer.Argument(help="Label (letters, digits, '-').")],
    url: Annotated[str, typer.Option(help="Streamable HTTP endpoint URL.")],
    header: HeaderOpt = None,
    description: Annotated[str | None, typer.Option(help="Description.")] = None,
) -> None:
    """Register an upstream MCP server."""
    from electric_castle_gw.schemas.admin import McpServerIn
    from electric_castle_gw.services import mcp_servers

    try:
        body = McpServerIn(
            label=label, url=url, headers=_parse_headers(header), description=description
        )
    except ValidationError as exc:
        raise _fail("invalid label: use 1-32 letters, digits or '-'", code=2) from exc

    async def run(rt: Runtime, session: AsyncSession) -> Any:
        return mcp_servers.to_out(rt.cipher, await mcp_servers.create(session, rt.cipher, body))

    out = _run(_settings(ctx), run)
    typer.echo(f"MCP server {out.label} added (id {out.id})")


@mcp_app.command("list")
def mcp_list(ctx: typer.Context, as_json: JsonOpt = False) -> None:
    """List MCP servers."""
    from electric_castle_gw.services import mcp_servers

    async def fetch(rt: Runtime, session: AsyncSession) -> list[Any]:
        return [mcp_servers.to_out(rt.cipher, s) for s in await mcp_servers.list_all(session)]

    rows = _run(_settings(ctx), fetch)
    if as_json:
        _echo_json(rows)
    elif not rows:
        typer.echo("no MCP servers")
    else:
        _table(
            [(str(s.id), s.label, "enabled" if s.enabled else "disabled", s.url) for s in rows],
            ("ID", "LABEL", "STATE", "URL"),
        )


@mcp_app.command("tools")
def mcp_tools(
    ctx: typer.Context,
    server: Annotated[str, typer.Argument(help="Label or id.")],
    as_json: JsonOpt = False,
) -> None:
    """Connect to an MCP server and list its tools."""
    from electric_castle_gw.services import mcp_servers

    async def fetch(rt: Runtime, session: AsyncSession) -> list[Any]:
        return await mcp_servers.live_tools(
            rt.mcp_manager, await mcp_servers.resolve(session, server)
        )

    tools = _run(_settings(ctx), fetch)
    if as_json:
        _echo_json(tools)
    elif not tools:
        typer.echo("no tools")
    else:
        _table(
            [(t.name, (t.description or "").splitlines()[0][:80]) for t in tools],
            ("TOOL", "DESCRIPTION"),
        )


@mcp_app.command("remove")
def mcp_remove(
    ctx: typer.Context, server: Annotated[str, typer.Argument(help="Label or id.")]
) -> None:
    """Delete an MCP server."""
    from electric_castle_gw.services import mcp_servers

    async def run(rt: Runtime, session: AsyncSession) -> None:
        await mcp_servers.delete(session, await mcp_servers.resolve(session, server))

    _run(_settings(ctx), run)
    typer.echo("removed")


# ------------------------------------------------------------------- usage


@app.command()
def usage(
    ctx: typer.Context,
    group_by: Annotated[
        Literal["key", "model", "key_model", "day"], typer.Option(help="Aggregation.")
    ] = "key",
    key: Annotated[str | None, typer.Option(help="Only this key (id or prefix).")] = None,
    model: Annotated[str | None, typer.Option(help="Only this public model name.")] = None,
    since: Annotated[datetime | None, typer.Option(help="From (inclusive, ISO 8601).")] = None,
    until: Annotated[datetime | None, typer.Option(help="Until (exclusive, ISO 8601).")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Show aggregated token usage."""
    from electric_castle_gw.services import keys
    from electric_castle_gw.services import usage as usage_svc

    async def fetch(rt: Runtime, session: AsyncSession) -> Any:
        key_id = (await keys.resolve(session, key)).id if key else None
        return await usage_svc.report(session, group_by, key_id, model, since, until)

    report = _run(_settings(ctx), fetch)
    if as_json:
        typer.echo(report.model_dump_json(indent=2, exclude_unset=True))
        return
    if not report.data:
        typer.echo("no usage")
        return
    group_cols = {
        "key": ("api_key_id",),
        "model": ("model_name",),
        "key_model": ("api_key_id", "model_name"),
        "day": ("day",),
    }[group_by]
    header = (
        *(c.upper() for c in group_cols),
        "REQUESTS",
        "INPUT",
        "OUTPUT",
        "TOTAL",
        "COST $",
        "AVG MS",
    )
    _table(
        [
            (
                *(str(getattr(r, c)) for c in group_cols),
                str(r.requests),
                str(r.input_tokens or 0),
                str(r.output_tokens or 0),
                str(r.total_tokens),
                f"{r.cost:.4f}",
                f"{r.avg_latency_ms:.0f}",
            )
            for r in report.data
        ],
        header,
    )


def _aware(value: datetime | None) -> datetime | None:
    from datetime import UTC

    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)
