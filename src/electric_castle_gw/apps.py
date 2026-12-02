"""ASGI applications: the public (inference) app and the admin app.

Both read shared resources from ``app.state.runtime``; neither manages a lifespan of its own, the
caller enters ``Runtime.started()`` around them."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.routing import Route

from electric_castle_gw import __version__
from electric_castle_gw.api import admin, models, responses
from electric_castle_gw.errors import (
    GatewayError,
    gateway_error_handler,
    validation_error_handler,
)
from electric_castle_gw.openapi import ApiKind, install_openapi
from electric_castle_gw.runtime import Runtime

SWAGGER_UI = {"persistAuthorization": True, "displayRequestDuration": True, "tryItOutEnabled": True}


def _base_app(runtime: Runtime, kind: ApiKind, title: str, docs: bool) -> FastAPI:
    app = FastAPI(
        title=title,
        version=__version__,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
        swagger_ui_parameters=SWAGGER_UI,
    )
    app.state.runtime = runtime
    app.add_exception_handler(GatewayError, gateway_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_error_handler)  # type: ignore[arg-type]
    install_openapi(app, kind)

    @app.get("/healthz", tags=["Ops"], summary="Liveness check")
    async def healthz() -> dict[str, Any]:
        return {"status": "ok"}

    return app


def create_public_app(runtime: Runtime) -> FastAPI:
    """Inference listener: /v1/responses, /v1/models, /mcp."""
    app = _base_app(
        runtime,
        "public",
        "Electric Castle AI Gateway",
        runtime.settings.public.openapi_enabled,
    )
    app.include_router(responses.router)
    app.include_router(models.router)
    app.router.routes.append(Route("/mcp", endpoint=runtime.mcp_endpoint))
    return app


def create_admin_app(runtime: Runtime) -> FastAPI:
    """Admin listener: /admin/*."""
    app = _base_app(
        runtime,
        "admin",
        "Electric Castle AI Gateway - Admin",
        runtime.settings.admin.openapi_enabled,
    )
    app.include_router(admin.router)
    return app
