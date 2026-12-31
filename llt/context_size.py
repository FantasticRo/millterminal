"""How much context the loaded model has, and how a build call may spend it."""
from __future__ import annotations

import json
import os
import urllib.request

FALLBACK_CONTEXT = 8192   # the documented minimum, used when the server does not say
SMALL_ANSWER_TOKENS = 3000
MIN_THINK_TOKENS = 512    # less than this is not worth a separate call
_MARGIN_TOKENS = 256
_CHARS_PER_TOKEN = 3      # deliberately low, so prompts are over-counted
_TIMEOUT_S = 3


def _get_json(url: str):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=_TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - any failure only means "unknown"
        return {}
    return data if isinstance(data, dict) else {}


def _positive(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def loaded_context(endpoint: str, model: str) -> int:
    """LLT_CONTEXT_TOKENS, else what LM Studio or llama.cpp reports, else 8192."""
    try:
        override = _positive(int(os.environ.get("LLT_CONTEXT_TOKENS") or 0))
    except ValueError:
        override = None
    if override:
        return override
    base = endpoint.rstrip("/")
    root = base[:-3] if base.endswith("/v1") else base
    rows = _get_json(root + "/api/v0/models").get("data")
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("id") == model:
            # Only the loaded size counts: the model's maximum may be far larger.
            size = _positive(row.get("loaded_context_length"))
            if size:
                return size
    settings = _get_json(root + "/props").get("default_generation_settings")
    size = _positive(settings.get("n_ctx")) if isinstance(settings, dict) else None
    return size or FALLBACK_CONTEXT


def build_budget(context: int, prompt_chars: int, think_tokens: int | None,
                 max_tokens: int | None) -> tuple[int, int | None]:
    """``(think, answer)`` token limits that fit in ``context`` with the prompt."""
    answer = min(max_tokens, max(SMALL_ANSWER_TOKENS, context // 4)) if max_tokens else None
    room = (context - prompt_chars // _CHARS_PER_TOKEN
            - (answer or SMALL_ANSWER_TOKENS) - _MARGIN_TOKENS)
    think = min(think_tokens or 0, room)
    return (think if think >= MIN_THINK_TOKENS else 0), answer
