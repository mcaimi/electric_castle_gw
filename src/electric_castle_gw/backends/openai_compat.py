"""Adapter for any upstream that implements the OpenAI Chat Completions API
(OpenAI, vLLM, Ollama, LM Studio, TGI, KServe/OpenShift AI, LiteLLM, ...)."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from electric_castle_gw.crypto import Cipher
from electric_castle_gw.db.models import Backend
from electric_castle_gw.errors import GatewayError


def _headers(cipher: Cipher, backend: Backend) -> dict[str, str]:
    headers = {"content-type": "application/json", **cipher.decrypt_headers(backend.headers_enc)}
    key = cipher.decrypt(backend.api_key_enc)
    if key:
        headers["authorization"] = f"Bearer {key}"
    return headers


def _url(backend: Backend, path: str) -> str:
    return backend.base_url.rstrip("/") + path


async def _raise_upstream(resp: httpx.Response) -> None:
    body = (await resp.aread()).decode(errors="replace")
    message = body
    try:
        parsed = json.loads(body)
        err = parsed.get("error", parsed)
        message = err.get("message", body) if isinstance(err, dict) else str(err)
    except (ValueError, AttributeError):
        pass
    # Upstream 4xx are usually caused by the request (bad params, context too long): pass
    # them through as 400.
    status = (
        400
        if 400 <= resp.status_code < 500 and resp.status_code not in (401, 403, 404, 429)
        else 502
    )
    if resp.status_code == 429:
        status = 429
    raise GatewayError(
        status, f"Upstream error ({resp.status_code}): {message[:1000]}", "upstream_error"
    )


class OpenAICompatAdapter:
    def __init__(self, client: httpx.AsyncClient, cipher: Cipher, default_timeout_s: float) -> None:
        self.client = client
        self.cipher = cipher
        self.default_timeout_s = default_timeout_s

    def _timeout(self, backend: Backend) -> httpx.Timeout:
        return httpx.Timeout(backend.timeout_seconds or self.default_timeout_s, connect=10.0)

    async def stream_chat(
        self, backend: Backend, payload: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        body = {**payload, "stream": True, "stream_options": {"include_usage": True}}
        try:
            async with self.client.stream(
                "POST",
                _url(backend, "/chat/completions"),
                json=body,
                headers=_headers(self.cipher, backend),
                timeout=self._timeout(backend),
            ) as resp:
                if resp.status_code >= 400:
                    await _raise_upstream(resp)
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if "error" in chunk and not chunk.get("choices"):
                        err = chunk["error"]
                        msg = err.get("message") if isinstance(err, dict) else str(err)
                        raise GatewayError(502, f"Upstream error: {msg}", "upstream_error")
                    yield chunk
        except httpx.HTTPError as e:
            raise GatewayError(
                502, f"Upstream connection error: {e.__class__.__name__}: {e}", "upstream_error"
            ) from e

    async def list_models(self, backend: Backend) -> list[str]:
        try:
            resp = await self.client.get(
                _url(backend, "/models"),
                headers=_headers(self.cipher, backend),
                timeout=self._timeout(backend),
            )
        except httpx.HTTPError as e:
            raise GatewayError(502, f"Upstream connection error: {e}", "upstream_error") from e
        if resp.status_code >= 400:
            await _raise_upstream(resp)
        return [m["id"] for m in resp.json().get("data", [])]
