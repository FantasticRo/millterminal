#!/usr/bin/env python3
r"""Calling a local model, through ``local_llm.py`` rather than around it.

We shell out to the existing helper instead of talking to LM Studio's HTTP API
directly. That is not laziness -- it is what keeps this loop inside the project's
existing accounting:

  * every call lands in the telemetry DB of the helper
    with its token-savings row, so ``/offload-audit`` sees this loop's work;
  * the inflight markers stay correct, so ``lms_idle_unload.py`` will not evict a
    model out from under a running stage;
  * the timeout policy is resolved by the one module that owns it.

THE TIMEOUT HANDSHAKE (CLAUDE.md makes this a hard rule, and it is worth restating
because the reason is not obvious): whoever gives up FIRST decides how the call is
recorded. If we kill the child, ``local_llm.py`` never writes its row and the call is
later reconciled as ``status='aborted'`` -- indistinguishable from a crash. If it
times out on its own budget it writes a clean ``status='timeout'`` row with the role,
model and latency. So we always ask for the budget, wait ``caller_timeout_s``, and
hand ``generation_s`` back via ``--timeout``. Never a hardcoded integer.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .config import LOCAL_LLM, StageSpec


class LocalLLMError(RuntimeError):
    """A local call failed in a way the loop must record rather than swallow."""


# local_llm.py prints one accounting line to stderr per call. Reading it here means
# the loop knows its own token economics without a second round-trip to the
# telemetry DB.
#
# CAREFUL: the two shapes do not agree on what "out" counts, and conflating them
# makes healthy calls look like failures.
#
#   success   local 303in/76out, reasoning 307 discarded, 51382ms
#             ^ 76 is CONTENT; the 307 reasoning tokens are separate
#   no output local 317in/4000out (reasoning 3997), 126707ms
#             ^ 4000 is the COMPLETION total, reasoning included
#
# (See savings_line() in local_llm.py: the first branch prints s['content_tokens'],
# the second prints usage['completion_tokens'].) We normalise both to a total, and
# take "did it produce an answer" from the explicit NO CONTENT marker rather than
# from arithmetic -- a runaway can leave a few stray tokens that are not an answer.
_USAGE_IO = re.compile(r"local (\d+)in/(\d+)out")
_USAGE_REASONING = re.compile(r"reasoning (\d+)")
_NO_CONTENT = "NO CONTENT returned"


@dataclass
class LLMResult:
    text: str
    role: str
    model: str
    seconds: float
    timed_out: bool = False
    stderr: str = ""
    prompt_tokens: int = 0
    output_tokens: int = 0      # total generated: answer + reasoning
    reasoning_tokens: int = 0
    no_content: bool = False    # local_llm said the call produced no answer at all
    # True unless a backend (HermesBackend) reports that some usage count it
    # asked for came back None rather than measured -- Hermes does not always
    # report tokens, and a silent 0 would look like a free call rather than an
    # unmeasured one.
    usage_measured: bool = True

    @property
    def ok(self) -> bool:
        return bool(self.text.strip()) and not self.timed_out

    @property
    def content_tokens(self) -> int:
        """Tokens that actually became an answer. The gap between this and
        `output_tokens` is what the model spent thinking, and it is the single most
        useful number for tuning a stage."""
        return 0 if self.no_content else max(0, self.output_tokens - self.reasoning_tokens)

    @property
    def reasoning_share(self) -> float:
        return self.reasoning_tokens / self.output_tokens if self.output_tokens else 0.0

    @property
    def hit_ceiling(self) -> bool:
        """The runaway signature: the whole allowance went to thinking and no answer
        came back. Taken from local_llm's explicit marker, not from arithmetic --
        a runaway can leave a handful of stray tokens that are not an answer."""
        return self.no_content and self.output_tokens > 0


def parse_usage(stderr: str) -> tuple[int, int, int]:
    """(prompt_tokens, total_output_tokens, reasoning_tokens) from local_llm's stderr.

    Normalised so `total_output` always includes reasoning, whichever shape the line
    took. A healthy `76out, reasoning 307 discarded` is therefore 383 total, not 76 --
    reading it as 76 makes reasoning look larger than output and flags a perfectly
    good call as a runaway.
    """
    text = stderr or ""
    io = _USAGE_IO.search(text)
    if not io:
        return 0, 0, 0
    rs = _USAGE_REASONING.search(text)
    prompt = int(io.group(1))
    out = int(io.group(2))
    reasoning = int(rs.group(1)) if rs else 0
    if _NO_CONTENT in text:
        return prompt, out, reasoning          # `out` is already the total
    return prompt, out + reasoning, reasoning  # `out` was content only


def had_no_content(stderr: str) -> bool:
    return _NO_CONTENT in (stderr or "")


_DEFAULT_BUDGET = {"generation_s": 240, "load_s": 240, "caller_timeout_s": 510}


def _use_builtin_client() -> bool:
    """True when calls go through the built-in client rather than the helper.

    That is the default (no `LOCAL_LLM_PATH`), or an explicit `LLT_STREAM_BACKEND=1`.
    """
    return not os.environ.get("LOCAL_LLM_PATH") or os.environ.get("LLT_STREAM_BACKEND") == "1"


def _budget(role: str, model: str | None) -> dict:
    """Resolve this call's timeout budget from the policy that owns it.

    Falls back to the documented defaults only if the helper cannot be asked --
    a missing helper should not mean an unbounded wait.
    """
    if not os.environ.get("LOCAL_LLM_PATH"):
        return dict(_DEFAULT_BUDGET)
    cmd = [sys.executable, str(LOCAL_LLM), "--agent", role, "--print-timeout"]
    if model:
        cmd += ["--model", model]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout)
    except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError):
        pass
    return dict(_DEFAULT_BUDGET)


def call(
    spec: StageSpec,
    prompt: str,
    *,
    want_json: bool = False,
    system: str | None = None,
    log_dir: Path | None = None,
    prefill: str = "",
    extra_stops: Sequence[str] = (),
) -> LLMResult:
    """Run one stage's model over `prompt` and return its raw text.

    With no `LOCAL_LLM_PATH` (or `LLT_STREAM_BACKEND=1`) the built-in streaming
    client answers and no subprocess is started. Otherwise the helper is used.

    The prompt goes via ``--file``: it is routinely tens of kilobytes of code and
    test output, which would blow past the Windows command-line length limit and
    would be unreadable in the process list besides.
    """
    if spec.is_deterministic:
        raise LocalLLMError(
            f"stage {spec.name!r} is deterministic and must not call a model"
        )

    if _use_builtin_client():
        from .stream_backend import StreamBackend
        return StreamBackend().call(
            spec, prompt, want_json=want_json, system=system, log_dir=log_dir,
            prefill=prefill, extra_stops=extra_stops,
        )

    role, model = spec.role, spec.model
    budget = _budget(role, model)
    gen_s = int(budget.get("generation_s", 240))
    caller_s = int(budget.get("caller_timeout_s", gen_s + 270))

    # A stage may cap its own generation budget below the model-class default.
    # This is the supported override order (`--timeout` beats the role and the class),
    # so local_llm still gives up first and logs a clean `timeout` row rather than
    # being killed from above and reconciled as `aborted`.
    #
    # Why any stage would want this: a reasoning model can fail to terminate. Run 2
    # had two reviews burn their entire 2500-token allowance on reasoning and return
    # NO content, at 558s and 568s -- 42% of that run's wall time, for nothing. The
    # useful reviews finished in 51-179s. Capping review turns a 9.5-minute total
    # loss into a bounded one.
    if spec.timeout_s:
        gen_s = int(spec.timeout_s)
        caller_s = gen_s + int(budget.get("load_s", 240)) + int(budget.get("caller_grace_s", 30))

    tmp = Path(tempfile.mkdtemp(prefix="llt_prompt_"))
    prompt_file = tmp / f"{spec.name}.txt"
    prompt_file.write_text(prompt, encoding="utf-8")

    cmd = [
        sys.executable,
        str(LOCAL_LLM),
        "--agent", role,
        "--model", model,
        "--file", str(prompt_file),
        "--timeout", str(gen_s),
    ]
    if spec.temperature is not None:
        cmd += ["--temp", str(spec.temperature)]
    if spec.max_tokens:
        cmd += ["--max-tokens", str(spec.max_tokens)]
    if want_json:
        cmd.append("--json")
    if system:
        cmd += ["--system", system]

    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=caller_s,
        )
        out, err, rc = proc.stdout or "", proc.stderr or "", proc.returncode
    except subprocess.TimeoutExpired:
        # We outlasted our own grace period, which should be unreachable given the
        # handshake above. Record it honestly rather than pretending it returned.
        out, err, rc, timed_out = "", f"caller timeout after {caller_s}s", 1, True
    finally:
        try:
            prompt_file.unlink(missing_ok=True)
            tmp.rmdir()
        except OSError:
            pass

    elapsed = time.monotonic() - started

    ptok, otok, rtok = parse_usage(err)

    if log_dir is not None:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            # The system prompt is logged too when a stage overrides the role's.
            # Otherwise the log claims to hold the exact bytes sent while silently
            # omitting the ones that decide the answer's shape.
            sys_block = f"## system\n\n{system}\n\n" if system else ""
            (log_dir / f"{stamp}_{spec.name}.md").write_text(
                f"# {spec.name} / {role} / {model}\n\n"
                f"elapsed {elapsed:.1f}s  rc={rc}  "
                f"tokens {ptok}in/{otok}out (reasoning {rtok})\n\n"
                f"{sys_block}## prompt\n\n{prompt}\n\n## output\n\n{out}\n",
                encoding="utf-8",
            )
        except OSError:
            pass

    if rc != 0 and not out.strip():
        raise LocalLLMError(f"{spec.name}: local_llm exited {rc}: {err.strip()[:300]}")

    return LLMResult(
        text=out.strip(), role=role, model=model,
        seconds=elapsed, timed_out=timed_out, stderr=err.strip()[:2000],
        prompt_tokens=ptok, output_tokens=otok, reasoning_tokens=rtok,
        no_content=had_no_content(err),
    )


def parse_json(text: str) -> object:
    """Best-effort JSON recovery from a model's answer.

    Small models wrap JSON in prose or fences even when told not to. We try strict
    parse, then a fenced block, then the outermost brace/bracket span. If none of
    those yield JSON we raise -- silently returning ``{}`` here would turn a
    malformed plan into an empty, plausible-looking one.
    """
    text = (text or "").strip()
    if not text:
        raise LocalLLMError("empty response where JSON was required")

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Gemma 4 occasionally backslash-escapes punctuation JSON does not permit,
    # e.g. ``"memory:\) connection"``. Remove only those invalid escapes;
    # valid JSON escapes (including ``\\`` and ``\uXXXX``) remain untouched.
    repaired = re.sub(r'\\(?!["\\/bfnrtu])', '', text)
    if repaired != text:
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            pass

    if "```" in text:
        for chunk in text.split("```")[1::2]:
            body = chunk.split("\n", 1)[-1] if chunk[:20].strip().lower().startswith("json") else chunk
            try:
                return json.loads(body.strip())
            except json.JSONDecodeError:
                continue

    for opener, closer in (("[", "]"), ("{", "}")):
        i, j = repaired.find(opener), repaired.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(repaired[i : j + 1])
            except json.JSONDecodeError:
                continue

    raise LocalLLMError(f"could not parse JSON from response: {text[:200]!r}")
