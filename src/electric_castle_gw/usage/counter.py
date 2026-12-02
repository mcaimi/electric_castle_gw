"""Token estimation used only when an upstream does not report usage."""

import json
from functools import lru_cache
from typing import Any

import structlog

log = structlog.get_logger(__name__)


@lru_cache(maxsize=1)
def _encoder() -> Any:
    try:
        import tiktoken

        return tiktoken.get_encoding("o200k_base")
    except Exception as e:  # offline / no cached BPE file
        log.warning("tiktoken_unavailable", error=str(e), fallback="4 chars per token")
        return None


def count_text(text: str) -> int:
    if not text:
        return 0
    enc = _encoder()
    if enc is None:
        return max(1, len(text) // 4)
    return len(enc.encode(text, disallowed_special=()))


def estimate_prompt_tokens(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> int:
    # ~4 tokens of framing per message, roughly matching OpenAI's chat format overhead.
    total = 3
    for m in messages:
        total += 4
        content = m.get("content")
        if isinstance(content, str):
            total += count_text(content)
        elif isinstance(content, list):
            total += sum(count_text(p.get("text", "")) for p in content if isinstance(p, dict))
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function", {})
            total += count_text(fn.get("name", "")) + count_text(fn.get("arguments", ""))
    if tools:
        total += count_text(json.dumps(tools))
    return total
