"""StreamBackend against a real localhost SSE /v1/completions server."""

from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.backend import LocalHelperBackend, resolve_default_backend  # noqa: E402
from llt.config import StageSpec  # noqa: E402
from llt.stream_backend import StreamBackend  # noqa: E402

RUNAWAY_UNIT = "x" * 79 + "\n"


class _Handler(BaseHTTPRequestHandler):
    mode = "normal"
    seen: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n))
        type(self).seen.append(body)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            if type(self).mode == "normal":
                for piece in ["def a():\n", "    return 1\n"]:
                    self._send(piece)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            elif type(self).mode == "leaked_patch":
                for piece in [
                    "draft reasoning === REPLACE: f ===\ndef f(): return 0\n</think>",
                    "=== REPLACE: f ===\ndef f():\n    return 2\n=== END ===\n",
                ]:
                    self._send(piece)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            elif type(self).mode == "patch_loop":
                for _ in range(2000):
                    self._send("<<<<<<< SEARCH\nold line\n=======\nnew line\n>>>>>>> REPLACE\n")
                    time.sleep(0.005)
            elif type(self).mode == "prose":
                for _ in range(2000):
                    self._send("The quick brown fox jumps over the lazy dog again and again. ")
                    time.sleep(0.005)
            else:
                for _ in range(2000):
                    self._send(RUNAWAY_UNIT)
                    time.sleep(0.005)
        except (BrokenPipeError, ConnectionError, OSError):
            pass

    def _send(self, text):
        data = json.dumps({"choices": [{"text": text}]})
        self.wfile.write(f"data: {data}\n\n".encode())
        self.wfile.flush()


@pytest.fixture()
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("LOCAL_LLM_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.setenv("LOCAL_LLM_JSONL", "0")
    _Handler.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()
    srv.server_close()


def _spec():
    return StageSpec(name="build", model="recursivesi/flint", role="codegen", max_tokens=500)


def test_normal_completion_with_prefill(server, tmp_path):
    _Handler.mode = "normal"
    logs = tmp_path / "sidecars"
    res = StreamBackend(endpoint=server).call(
        _spec(), "write a.py", prefill="=== FILE: a.py ===\n",
        extra_stops=("=== STOP ===",), log_dir=logs,
    )
    assert res.text.startswith("=== FILE: a.py ===\ndef a():")
    assert "return 1" in res.text
    sent = _Handler.seen[0]
    assert sent["prompt"].endswith("=== FILE: a.py ===\n")
    assert "=== STOP ===" in sent["stop"] or "=== END ===" in sent["stop"]
    assert sent["stream"] is True
    names = sorted(p.name for p in logs.iterdir())
    assert any("prompt" in n for n in names) and any("output" in n for n in names)


def test_runaway_aborts_early(server):
    _Handler.mode = "runaway"
    t0 = time.monotonic()
    res = StreamBackend(endpoint=server).call(_spec(), "go")
    assert time.monotonic() - t0 < 1.0
    assert res.no_content is True
    assert "repeated" in res.stderr


def test_rejects_non_local_endpoint():
    from llt.llm import LocalLLMError
    with pytest.raises(LocalLLMError):
        StreamBackend(endpoint="http://example.com/v1").call(_spec(), "x")


def test_strips_leaked_think_and_omits_end_stop_when_no_prefill(server):
    _Handler.mode = "leaked_patch"
    res = StreamBackend(endpoint=server).call(
        _spec(), "patch mod.py", prefill="", extra_stops=("=== END ===",)
    )
    assert res.text.startswith("=== REPLACE: f ===")
    assert "draft reasoning" not in res.text
    sent = _Handler.seen[0]
    assert "=== END ===" not in sent.get("stop", [])


def test_resolve_default_backend_toggle(monkeypatch):
    monkeypatch.delenv("LLT_STREAM_BACKEND", raising=False)
    assert isinstance(resolve_default_backend(), LocalHelperBackend)
    monkeypatch.setenv("LLT_STREAM_BACKEND", "1")
    assert isinstance(resolve_default_backend(), StreamBackend)
    monkeypatch.setenv("LLT_STREAM_BACKEND", "0")
    assert isinstance(resolve_default_backend(), LocalHelperBackend)


def test_forwards_role_top_p_top_k(server, monkeypatch):
    _Handler.mode = "normal"
    be = StreamBackend(endpoint=server)
    mod = be._module()
    real = mod.load_config
    def cfg():
        c = dict(real())
        roles = dict(c.get("roles") or {})
        roles["codegen"] = {**roles.get("codegen", {}), "top_p": 0.95, "top_k": 20}
        c["roles"] = roles
        return c
    monkeypatch.setattr(mod, "load_config", cfg)
    be.call(_spec(), "write a.py", prefill="=== FILE: a.py ===\n")
    sent = _Handler.seen[0]
    assert sent["top_p"] == 0.95
    assert sent["top_k"] == 20


def test_unprefilled_delimiter_prose_runaway_aborts_fast(server):
    _Handler.mode = "prose"
    t0 = time.monotonic()
    res = StreamBackend(endpoint=server).call(
        _spec(), "build", prefill="", extra_stops=("=== END ===",)
    )
    assert time.monotonic() - t0 < 1.0
    assert res.no_content is True
    assert "prose runaway" in res.stderr


def test_plain_call_without_end_stop_not_prose_guarded(server):
    _Handler.mode = "prose"
    res = StreamBackend(endpoint=server).call(_spec(), "plan")
    assert "prose runaway" not in res.stderr


def test_patch_prefill_without_spec_max_tokens_gets_4096_cap(server):
    _Handler.mode = "normal"
    spec = StageSpec(name="build", model="recursivesi/flint", role="codegen", max_tokens=None)
    StreamBackend(endpoint=server).call(spec, "patch", prefill="<<<<<<< SEARCH\n")
    assert _Handler.seen[0]["max_tokens"] == 4096


def test_explicit_spec_max_tokens_preserved_for_patch(server):
    _Handler.mode = "normal"
    StreamBackend(endpoint=server).call(_spec(), "patch", prefill="<<<<<<< SEARCH\n")
    assert _Handler.seen[0]["max_tokens"] == 500


def test_patch_loop_runaway_aborts_fast(server):
    _Handler.mode = "patch_loop"
    spec = StageSpec(name="build", model="recursivesi/flint", role="codegen", max_tokens=None)
    t0 = time.monotonic()
    res = StreamBackend(endpoint=server).call(spec, "patch", prefill="<<<<<<< SEARCH\n")
    assert time.monotonic() - t0 < 1.0
    assert res.no_content is True
    assert "patch runaway" in res.stderr


def test_flint_review_phase1_sends_nowait_logit_bias_and_800_budget_only_in_think(server):
    _Handler.mode = "normal"
    spec = StageSpec(name="review", model="recursivesi/flint", role="chunkdiag", max_tokens=None)
    res = StreamBackend(endpoint=server).call(spec, "diagnose failing test")
    assert res.text
    assert len(_Handler.seen) == 2
    think_req, ans_req = _Handler.seen
    assert think_req["max_tokens"] == 800
    assert think_req["prompt"].endswith("<think>")
    assert "logit_bias" in think_req
    assert think_req["logit_bias"].get("19914") == -100  # " Wait"
    assert think_req["logit_bias"].get("77976") == -100  # " Hmm"
    assert think_req["logit_bias"].get("28127") == -100  # " Alternatively"
    # Phase 2 (answer) must NEVER carry thinking logit_bias and closes </think>
    assert "logit_bias" not in ans_req
    assert ans_req["prompt"].endswith("</think>")
    assert ans_req["max_tokens"] == 450


def test_flint_review_env_overrides_can_disable_bias_and_tune_budget(server, monkeypatch):
    _Handler.mode = "normal"
    monkeypatch.setenv("LLT_REVIEW_LOGIT_BIAS", "0")
    monkeypatch.setenv("LLT_REVIEW_THINK_TOKENS", "1200")
    spec = StageSpec(name="review", model="recursivesi/flint", role="chunkdiag", max_tokens=None)
    StreamBackend(endpoint=server).call(spec, "diagnose failing test")
    think_req, _ans_req = _Handler.seen
    assert think_req["max_tokens"] == 1200
    assert "logit_bias" not in think_req


def _think_spec(**kw):
    return StageSpec(name="build", role="codegen",
                     **{"model": "recursivesi/flint", "think_tokens": 9000,
                        "max_tokens": 500, **kw})


def test_flint_build_thinks_then_answers_with_its_own_cap(server, monkeypatch):
    monkeypatch.setenv("LLT_CONTEXT_TOKENS", "100000")
    _Handler.mode = "normal"
    res = StreamBackend(endpoint=server).call(
        _think_spec(), "write a", prefill="=== FILE: a.py ===\n", extra_stops=["=== END ==="])
    think_req, ans_req = _Handler.seen
    assert think_req["max_tokens"] == 9000 and think_req["prompt"].endswith("<think>")
    assert "</think>" in think_req["stop"] and "logit_bias" not in think_req
    assert ans_req["max_tokens"] == 500
    assert ans_req["prompt"].endswith("    return 1\n</think>=== FILE: a.py ===\n")
    assert res.text.startswith("=== FILE: a.py ===") and res.text.count("def a()") == 1
    assert res.reasoning_tokens == 2 and res.output_tokens == 4


@pytest.mark.parametrize("kw", [{"think_tokens": None}, {"think_tokens": 0},
                                {"model": "google/gemma-4-12b"}, {"model": "other-model"}])
def test_build_without_a_think_budget_or_flint_makes_one_call(server, kw):
    _Handler.mode = "normal"
    StreamBackend(endpoint=server).call(_think_spec(**kw), "write a")
    assert len(_Handler.seen) == 1


def test_unknown_context_shrinks_both_build_limits(server, monkeypatch):
    monkeypatch.delenv("LLT_CONTEXT_TOKENS", raising=False)
    _Handler.mode = "normal"
    StreamBackend(endpoint=server).call(_think_spec(think_tokens=16000, max_tokens=6000), "write a")
    think_req, ans_req = _Handler.seen
    assert ans_req["max_tokens"] == 3000
    assert 512 <= think_req["max_tokens"] < 8192 - 3000


def test_no_room_to_think_goes_straight_to_the_answer(server, monkeypatch):
    monkeypatch.setenv("LLT_CONTEXT_TOKENS", "8192")
    _Handler.mode = "normal"
    StreamBackend(endpoint=server).call(_think_spec(), "x" * 24000)
    assert len(_Handler.seen) == 1
