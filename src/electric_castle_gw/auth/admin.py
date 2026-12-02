from __future__ import annotations

import hmac
from typing import TYPE_CHECKING, cast

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from electric_castle_gw.auth.keys import extract_key
from electric_castle_gw.errors import unauthorized

if TYPE_CHECKING:
    from electric_castle_gw.runtime import Runtime

admin_bearer = HTTPBearer(
    scheme_name="AdminKey",
    auto_error=False,
    description=(
        "Admin key (`admin.api_key` in gateway.toml), sent as `Authorization: Bearer <key>`."
    ),
)


async def require_admin(
    request: Request, _bearer: HTTPAuthorizationCredentials | None = Depends(admin_bearer)
) -> None:
    runtime = cast("Runtime", request.app.state.runtime)
    expected = runtime.settings.admin.api_key.get_secret_value().encode()
    supplied = (extract_key(request.headers) or "").encode()
    if not expected or not hmac.compare_digest(supplied, expected):
        raise unauthorized("Invalid admin key")
