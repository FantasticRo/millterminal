#!/usr/bin/env python3
"""The model-call seam: what actually answers a plan/research/build/review prompt.

Every stage goes through a `ModelBackend` rather than calling `llm.call` directly.
Today there is exactly one implementation, `LocalHelperBackend`, which is what
every stage has always used -- this module changes nothing about behaviour, only
where the call is made FROM, so a future backend (Bit, a Hermes Bot Mode profile)
can be swapped in per-call without touching `stages.py`'s prompts or `engine.py`'s
retry/gate/seal logic at all.
"""

from __future__ import annotations

import inspect
import os
from abc import abstractmethod
from pathlib import Path
from typing import Protocol, Sequence

from .config import StageSpec
from .llm import LLMResult


class ModelBackend(Protocol):
    @abstractmethod
    def call(
        self,
        spec: StageSpec,
        prompt: str,
        *,
        want_json: bool = False,
        system: str | None = None,
        log_dir: Path | None = None,
        prefill: str = "",
        extra_stops: Sequence[str] = (),
    ) -> LLMResult:
        ...


class LocalHelperBackend:
    """The default backend: `local_llm.py`, exactly as every stage calls it today.

    Resolved through `llt.stages` at call time rather than imported once here, so
    that the whole existing test suite -- which patches `stages.call` to fake a
    model's answer -- keeps intercepting the default path unchanged. `stages.call`
    IS `llm.call` unless a test has replaced it; this is not a second code path,
    only a late-bound way of reaching the one that already exists.
    """

    def call(
        self,
        spec: StageSpec,
        prompt: str,
        *,
        want_json: bool = False,
        system: str | None = None,
        log_dir: Path | None = None,
        prefill: str = "",
        extra_stops: Sequence[str] = (),
    ) -> LLMResult:
        from . import stages
        kwargs = dict(want_json=want_json, system=system, log_dir=log_dir)
        # Forward prefill/stops only when the (possibly patched) callable accepts
        # them; legacy test doubles without these kwargs get them safely dropped.
        if prefill or extra_stops:
            try:
                params = inspect.signature(stages.call).parameters
            except (TypeError, ValueError):
                params = {}
            has_var_kw = any(p.kind is p.VAR_KEYWORD for p in params.values())
            if prefill and (has_var_kw or "prefill" in params):
                kwargs["prefill"] = prefill
            if extra_stops and (has_var_kw or "extra_stops" in params):
                kwargs["extra_stops"] = extra_stops
        return stages.call(spec, prompt, **kwargs)


def resolve_default_backend() -> ModelBackend:
    """`StreamBackend` when LLT_STREAM_BACKEND=1, else the subprocess helper."""
    if os.environ.get("LLT_STREAM_BACKEND") == "1":
        from .stream_backend import StreamBackend
        return StreamBackend()
    return LocalHelperBackend()


DEFAULT_BACKEND: ModelBackend = LocalHelperBackend()
