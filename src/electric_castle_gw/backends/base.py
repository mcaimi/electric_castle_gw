from collections.abc import AsyncIterator
from typing import Any, Protocol

from electric_castle_gw.db.models import Backend


class BackendAdapter(Protocol):
    """Speaks to one kind of upstream. All adapters consume/produce Chat Completions shapes,
    which the Responses engine translates to and from the Responses API."""

    def stream_chat(
        self, backend: Backend, payload: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield Chat Completions stream chunks (already JSON-decoded)."""
        ...

    async def list_models(self, backend: Backend) -> list[str]:
        """Return upstream model ids."""
        ...
