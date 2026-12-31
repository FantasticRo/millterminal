"""Direct streaming HTTP backend with prefill, bounded-think review, stop tokens and runaway abort.

Talks to a local model server over SSE with a built-in client. If
`LOCAL_LLM_PATH` names a helper file, its telemetry and `inflight/` markers are
kept; otherwise nothing is written outside `log_dir`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .config import StageSpec
from .context_size import SMALL_ANSWER_TOKENS, build_budget, loaded_context
from .llm import LLMResult, LocalLLMError
from .prompt_format import preclosed_prompt_for, strip_leaked_reasoning
from .stream_guard import DEFAULT_STOPS, detect_stream_runaway

_LOG = logging.getLogger(__name__)
_LOCAL_HOSTS = {"127.0.0.1", "localhost"}
_CHECK_EVERY = 16
_REVIEW_THINK_TOKENS = 800
_REVIEW_ANSWER_TOKENS = 450
_PATCH_MAX_TOKENS = 4096
_MIN_THINK_TOKENS_PER_S = 20  # slowest speed the build thinking phase allows for

# Exact BPE token IDs for pure hesitation / self-reflection words in
# recursivesi/flint (flint-Q4_K_M.gguf, gpt2 BPE, 150,144 vocab):
# Wait/wait, Hmm/hmm/Hmmm, Alternatively/alternatively, Actually/actually,
# Maybe/maybe, Perhaps/perhaps, Oh/oh/Ah/ah, Oops/oops (with/without leading Ġ).
# Zero identifier subword collisions (never matches WaitForExit, Ohio, etc.).
# Applied ONLY during Phase 1 (`<think>`) of Flint review (`NOWAIT` suppression).
_FLINT_THINK_LOGIT_BIAS: dict[str, int] = {
    str(tok_id): -100
    for tok_id in (
        2849, 4202, 6392, 7373, 9310, 9941, 10962, 16812, 16834, 16896,
        16963, 19914, 20428, 22210, 22531, 28127, 29178, 30507, 34823, 37357,
        42765, 50685, 51764, 54270, 55833, 66894, 74973, 77976, 83467, 86989,
        91863, 96062, 98072, 124428, 125306, 128408, 137993, 139152, 141043,
    )
}


_DEFAULT_ENDPOINT = "http://localhost:1234/v1"


def _load_local_llm():
    """Load the optional helper named by LOCAL_LLM_PATH (never a profile default)."""
    raw = os.environ.get("LOCAL_LLM_PATH")
    if not raw:
        return None
    cand = Path(raw)
    if not cand.is_file():
        raise LocalLLMError(f"LOCAL_LLM_PATH does not point to a file: {cand}")
    spec = importlib.util.spec_from_file_location("_llt_local_llm", str(cand))
    if spec is None or spec.loader is None:
        raise LocalLLMError(f"cannot load local_llm.py from {cand}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _BuiltinClient:
    """Settings for the built-in client: no helper file, no telemetry."""

    def endpoint(self) -> str:
        return os.environ.get("LOCAL_LLM_ENDPOINT") or _DEFAULT_ENDPOINT

    def load_config(self) -> dict:
        """Read role settings from the JSON file named by LLT_ROLE_CONFIG, if any."""
        raw = os.environ.get("LLT_ROLE_CONFIG")
        if not raw:
            return {}
        try:
            data = json.loads(Path(raw).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


def _refused(err: str) -> bool:
    low = err.lower()
    return "refused" in low or "winerror 10061" in low


class StreamBackend:
    def __init__(self, endpoint: str | None = None, timeout_s: int | None = None):
        self._endpoint = endpoint
        self._timeout_s = timeout_s
        self._helper = None
        self._helper_loaded = False
        self._builtin = _BuiltinClient()

    def _helper_module(self):
        if not self._helper_loaded:
            self._helper = _load_local_llm()
            self._helper_loaded = True
        return self._helper

    def _module(self):
        return self._helper_module() or self._builtin

    def _stream_sse(
        self,
        endpoint: str,
        payload: dict,
        timeout: float,
        *,
        prefill_for_guard: str = "",
        require_delim: int = 0,
        path: str = "/completions",
    ) -> tuple[str, dict, int, str, bool, str]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            endpoint + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        )
        started = time.monotonic()
        pieces: list[str] = []
        usage: dict = {}
        nchunks = 0
        aborted = ""
        timed_out = False
        err = ""
        try:
            resp = opener.open(req, timeout=timeout)
            try:
                for raw in resp:
                    if time.monotonic() - started > timeout:
                        timed_out = True
                        break
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except ValueError:
                        continue
                    if obj.get("usage"):
                        usage = obj["usage"]
                    for ch in obj.get("choices") or []:
                        t = ch.get("text")
                        if t is None:
                            t = (ch.get("delta") or {}).get("content")
                        if t:
                            pieces.append(t)
                            nchunks += 1
                    if pieces and nchunks % _CHECK_EVERY == 0:
                        aborted = detect_stream_runaway(
                            prefill_for_guard + "".join(pieces),
                            require_delimiter_within=require_delim,
                        )
                        if aborted:
                            break
            finally:
                resp.close()
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
            timed_out = timed_out or "timed out" in str(exc).lower()
        return "".join(pieces), usage, nchunks, aborted, timed_out, err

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
        if spec.is_deterministic:
            raise LocalLLMError(
                f"stage {spec.name!r} is deterministic and must not call a model"
            )
        helper = self._helper_module()
        mod = helper or self._builtin
        endpoint = (
            self._endpoint
            or (helper.endpoint() if helper else None)
            or self._builtin.endpoint()
        ).rstrip("/")
        host = urllib.parse.urlparse(endpoint).hostname
        if host not in _LOCAL_HOSTS:
            raise LocalLLMError(f"stream backend is localhost only, got {host!r}")

        role, model = spec.role or "", spec.model or ""
        try:
            role_cfg = (mod.load_config().get("roles") or {}).get(role, {}) or {}
        except (Exception, SystemExit):  # noqa: BLE001
            role_cfg = {}
        sampling_extra = {
            key: role_cfg[key]
            for key in ("top_p", "top_k")
            if role_cfg.get(key) is not None
        }

        chat_mode = False
        try:
            if helper is not None:
                text_prompt, model_stop = helper.preclosed_prompt_for(
                    model, system, prompt, want_json
                )
            else:
                text_prompt, model_stop = preclosed_prompt_for(model, system, prompt, want_json)
        except ValueError:
            chat_mode = True
            text_prompt = (f"{system}\n\n" if system else "") + prompt
            model_stop = None

        default_timeout = int(role_cfg.get("timeout_s") or (420 if spec.name == "build" else 240))
        timeout = self._timeout_s or spec.timeout_s or default_timeout

        is_flint_review = (
            spec.name == "review"
            and "flint" in model.lower()
            and not want_json
            and not prefill
            and not chat_mode
            and text_prompt.endswith("<think></think>")
        )

        record = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "role": role, "trigger": "llt-stream-backend", "origin": None,
            "model": model, "request_mode": "completion-stream",
            "endpoint": endpoint, "system": system,
            "prompt": (text_prompt + prefill)[: getattr(mod, "PROMPT_LOG_CAP", 20000)],
            "prompt_sha256": hashlib.sha256((text_prompt + prefill).encode("utf-8")).hexdigest(),
            "prompt_len": len(text_prompt) + len(prefill), "image_paths": None,
            "output": None, "usage": None, "savings": None,
            "latency_ms": None, "ok": False, "error": None,
        }
        inflight = None
        if helper is not None:
            begin = getattr(helper, "register_inflight", None) or helper.begin_inflight
            inflight = begin(record)
        started = time.monotonic()

        if is_flint_review:
            open_think_prompt = text_prompt[:-len("</think>")]
            think_tokens = int(
                os.environ.get("LLT_REVIEW_THINK_TOKENS") or _REVIEW_THINK_TOKENS
            )
            use_nowait = os.environ.get("LLT_REVIEW_LOGIT_BIAS", "1") != "0"
            think_payload = {
                "model": model,
                "prompt": open_think_prompt,
                "stream": True,
                "temperature": 0.6,
                "max_tokens": think_tokens,
                "stop": ["</think>", "<|user|>", "<|end_of_text|>"],
                **sampling_extra,
            }
            if use_nowait:
                think_payload["logit_bias"] = dict(_FLINT_THINK_LOGIT_BIAS)
            think_body, u1, nc1, _ab1, timed_out1, err1 = self._stream_sse(
                endpoint, think_payload, min(timeout, 150)
            )
            think_part = "" if (err1 and not think_body and not timed_out1) else think_body
            closed_prompt = open_think_prompt + think_part + "</think>"
            ans_stops = [
                s for s in [*(model_stop or []), "</arg_value>", "</tool_call>", "<|eot_id|>", "<|end_of_text|>"]
                if s
            ]
            ans_payload = {
                "model": model,
                "prompt": closed_prompt,
                "stream": True,
                "temperature": spec.temperature if spec.temperature is not None else 0.2,
                "max_tokens": _REVIEW_ANSWER_TOKENS,
                "stop": list(dict.fromkeys(ans_stops))[:4],
                **sampling_extra,
            }
            rem_timeout = max(60.0, timeout - (time.monotonic() - started))
            body, u2, nc2, aborted, timed_out, err = self._stream_sse(
                endpoint, ans_payload, rem_timeout
            )
            usage = {
                "prompt_tokens": int((u2 or u1 or {}).get("prompt_tokens") or 0),
                "completion_tokens": int((u1 or {}).get("completion_tokens") or nc1)
                + int((u2 or {}).get("completion_tokens") or nc2),
                "reasoning_tokens": int((u1 or {}).get("completion_tokens") or nc1),
            }
            nchunks = nc1 + nc2
            r_tokens = int(usage["reasoning_tokens"])
            text_prompt_logged = closed_prompt
        else:
            think_usage, think_count = {}, 0
            think_budget, answer_cap = 0, spec.max_tokens
            if spec.name == "build" and (
                (spec.think_tokens or 0) > 0 or (spec.max_tokens or 0) > SMALL_ANSWER_TOKENS
            ):
                think_budget, answer_cap = build_budget(
                    loaded_context(endpoint, model), len(text_prompt) + len(prefill),
                    spec.think_tokens, spec.max_tokens)
            if (
                think_budget > 0
                and "flint" in model.lower()
                and not want_json
                and not chat_mode
                and text_prompt.endswith("<think></think>")
            ):
                # Think first, then close the channel so the answer keeps its own
                # prefill, stops and token cap. A failed call falls through with
                # empty thinking and the answer call reports the error.
                open_think_prompt = text_prompt[:-len("</think>")]
                think_body, think_usage, think_count, _, _, _ = self._stream_sse(
                    endpoint,
                    {
                        "model": model,
                        "prompt": open_think_prompt,
                        "stream": True,
                        "temperature": spec.temperature if spec.temperature is not None else 0.2,
                        "max_tokens": think_budget,
                        "stop": ["</think>", "<|user|>", "<|end_of_text|>"],
                        **sampling_extra,
                    },
                    max(timeout, think_budget / _MIN_THINK_TOKENS_PER_S),
                )
                text_prompt = open_think_prompt + think_body + "</think>"
            text_prompt_logged = text_prompt + prefill
            is_file_prefill = prefill.lstrip().startswith("=== FILE:")
            base_stops = [s for s in DEFAULT_STOPS if s != "=== END ===" or is_file_prefill]
            stops: list[str] = []
            for s in [
                *(model_stop or []),
                *base_stops,
                *[s for s in extra_stops if s != "=== END ===" or is_file_prefill],
            ]:
                if s and s not in stops:
                    stops.append(s)
            payload = {
                "model": model,
                "stream": True,
                "temperature": spec.temperature if spec.temperature is not None else 0.2,
                "stop": stops[:4] if len(stops) > 4 else stops,
                **sampling_extra,
            }
            if chat_mode:
                messages = []
                if system:
                    messages.append({"role": "system", "content": system})
                messages.append({"role": "user", "content": prompt + prefill})
                payload["messages"] = messages
            else:
                payload["prompt"] = text_prompt_logged
            if answer_cap:
                payload["max_tokens"] = answer_cap
            elif prefill.lstrip().startswith("<<<<<<< SEARCH"):
                payload["max_tokens"] = _PATCH_MAX_TOKENS
            expect_delimiters = "=== END ===" in extra_stops
            require_delim = 250 if expect_delimiters and not prefill else 0
            if len(stops) > 4:
                keep = [
                    s for s in [
                        *[x for x in extra_stops if x != "=== END ===" or is_file_prefill],
                        *(model_stop or []),
                        *base_stops,
                    ]
                    if s
                ]
                payload["stop"] = list(dict.fromkeys(keep))[:4]
            body, usage, nchunks, aborted, timed_out, err = self._stream_sse(
                endpoint,
                payload,
                timeout,
                prefill_for_guard=prefill,
                require_delim=require_delim,
                path="/chat/completions" if chat_mode else "/completions",
            )
            r_tokens = int(think_usage.get("completion_tokens") or think_count)
            if r_tokens:
                answer_tokens = int((usage or {}).get("completion_tokens") or nchunks)
                usage = {**(usage or {}), "completion_tokens": r_tokens + answer_tokens,
                         "reasoning_tokens": r_tokens}

        elapsed = time.monotonic() - started
        strip_fn = getattr(helper, "strip_leaked_reasoning", None) or strip_leaked_reasoning
        if body:
            body = strip_fn(body)
        if not body:
            text = ""
        elif chat_mode and prefill and body.startswith(prefill):
            text = body
        else:
            text = prefill + body
        usage = usage or {}
        ptok = int(usage.get("prompt_tokens") or 0)
        otok = int(usage.get("completion_tokens") or nchunks)

        record["latency_ms"] = int(elapsed * 1000)
        record["output"] = text
        record["usage"] = usage or None
        record["ok"] = bool(text.strip()) and not err and not aborted
        record["status"] = "timeout" if timed_out else ("ok" if record["ok"] else "error")
        record["error"] = err or (f"runaway abort: {aborted}" if aborted else None)
        if helper is not None:
            try:
                helper.finalize_inflight(inflight)
            except Exception:  # noqa: BLE001
                _LOG.exception("finalize_inflight failed for %s", spec.name)
            try:
                helper.write_log(record)
            except Exception:  # noqa: BLE001
                _LOG.exception("write_log failed for %s", spec.name)

        if log_dir is not None:
            try:
                log_dir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d_%H%M%S")
                (log_dir / f"{stamp}_{spec.name}.prompt.txt").write_text(text_prompt_logged, encoding="utf-8")
                (log_dir / f"{stamp}_{spec.name}.output.txt").write_text(text, encoding="utf-8")
            except OSError:
                pass

        if err and not text.strip() and not timed_out:
            if _refused(err):
                raise LocalLLMError(
                    f"{spec.name}: model server unavailable at {endpoint}: {err[:200]}"
                )
            raise LocalLLMError(f"{spec.name}: stream call failed: {err[:300]}")
        return LLMResult(
            text=text.strip(), role=role, model=model, seconds=elapsed,
            timed_out=timed_out, stderr=(aborted or err)[:2000],
            prompt_tokens=ptok, output_tokens=otok, reasoning_tokens=r_tokens,
            no_content=bool(aborted) or not text.strip(),
        )
