"""Runs the public and admin listeners in one process, sharing one ``Runtime``."""

from __future__ import annotations

import asyncio
import contextlib
import signal
from collections.abc import Generator
from types import FrameType

import httpx
import structlog
import uvicorn
from fastapi import FastAPI

from electric_castle_gw.apps import create_admin_app, create_public_app
from electric_castle_gw.config import Settings
from electric_castle_gw.runtime import Runtime

log = structlog.get_logger(__name__)


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signal handling to ``serve()``."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def _uvicorn_server(app: FastAPI, host: str, port: int) -> _Server:
    config = uvicorn.Config(
        app, host=host, port=port, lifespan="off", log_config=None, proxy_headers=False
    )
    return _Server(config)


async def _run(name: str, server: _Server, all_servers: list[_Server]) -> bool:
    """Serve until told to exit; on startup failure stop the other listeners. True on success."""
    try:
        await server.serve()
    except SystemExit:
        log.error(
            "listener_failed", listener=name, host=server.config.host, port=server.config.port
        )
        for other in all_servers:
            other.should_exit = True
        return False
    return True


@contextlib.contextmanager
def _signals(servers: list[_Server]) -> Generator[None]:
    def handle(sig: int, _frame: FrameType | None) -> None:
        for s in servers:
            if s.should_exit and sig == signal.SIGINT:
                s.force_exit = True
            s.should_exit = True

    try:
        originals = {sig: signal.signal(sig, handle) for sig in (signal.SIGINT, signal.SIGTERM)}
    except ValueError:  # not in the main thread (e.g. tests): no signal handling
        yield
        return
    try:
        yield
    finally:
        for sig, original in originals.items():
            signal.signal(sig, original)


async def serve(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
    servers_out: list[_Server] | None = None,
) -> int:
    """Run the gateway until SIGINT/SIGTERM. Returns a process exit code.

    ``servers_out`` receives the uvicorn servers (lets callers request shutdown).
    """
    runtime = Runtime(settings, http_client=http_client)
    named = [
        (
            "public",
            _uvicorn_server(create_public_app(runtime), settings.public.host, settings.public.port),
        )
    ]
    if settings.admin.enabled:
        named.append(
            (
                "admin",
                _uvicorn_server(
                    create_admin_app(runtime), settings.admin.host, settings.admin.port
                ),
            )
        )
    servers = [s for _, s in named]
    if servers_out is not None:
        servers_out.extend(servers)

    async with runtime.started():
        log.info(
            "gateway_starting",
            public=f"{settings.public.host}:{settings.public.port}",
            admin=f"{settings.admin.host}:{settings.admin.port}"
            if settings.admin.enabled
            else None,
        )
        with _signals(servers):
            results = await asyncio.gather(*(_run(n, s, servers) for n, s in named))
    return 0 if all(results) else 1
