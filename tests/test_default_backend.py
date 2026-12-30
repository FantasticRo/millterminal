"""The default route uses the built-in client; the helper route needs LOCAL_LLM_PATH."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import llm, stages  # noqa: E402
from llt.backend import DEFAULT_BACKEND, LocalHelperBackend, resolve_default_backend  # noqa: E402
from llt.config import StageSpec  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        type(self).seen.append(json.loads(self.rfile.read(n)))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunk = {"choices": [{"text": "hello there\n", "delta": {"content": "hello there\n"}}]}
        self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


@pytest.fixture
def server(monkeypatch):
    _Handler.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("LOCAL_LLM_ENDPOINT", f"http://127.0.0.1:{srv.server_port}/v1")
    yield srv
    srv.shutdown()
    srv.server_close()


def _no_subprocess(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("subprocess started")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)


def _spec():
    return StageSpec(name="build", role="builder", model="some-model")


def test_default_call_reaches_server_without_subprocess(server, monkeypatch, tmp_path):
    monkeypatch.delenv("LOCAL_LLM_PATH", raising=False)
    monkeypatch.delenv("LLT_STREAM_BACKEND", raising=False)
    _no_subprocess(monkeypatch)
    res = DEFAULT_BACKEND.call(_spec(), "say hi", log_dir=tmp_path)
    assert "hello there" in res.text
    assert _Handler.seen


def test_budget_defaults_without_subprocess(monkeypatch):
    monkeypatch.delenv("LOCAL_LLM_PATH", raising=False)
    _no_subprocess(monkeypatch)
    assert llm._budget("builder", "m") == {
        "generation_s": 240, "load_s": 240, "caller_timeout_s": 510,
    }


def test_helper_route_used_when_path_set(monkeypatch, tmp_path):
    helper = tmp_path / "local_llm.py"
    helper.write_text("", encoding="utf-8")
    monkeypatch.setenv("LOCAL_LLM_PATH", str(helper))
    monkeypatch.delenv("LLT_STREAM_BACKEND", raising=False)
    monkeypatch.setattr(llm, "LOCAL_LLM", helper)
    calls = []

    def fake_run(cmd, **k):
        calls.append(cmd)
        out = '{"generation_s": 5, "load_s": 5, "caller_timeout_s": 20}' if "--print-timeout" in cmd else "answer"
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    res = llm.call(_spec(), "p")
    assert res.text == "answer"
    assert any(str(helper) in c for c in calls[0])


def test_stream_flag_wins_over_helper(server, monkeypatch, tmp_path):
    helper = tmp_path / "missing_helper.py"
    monkeypatch.setenv("LOCAL_LLM_PATH", str(helper))
    monkeypatch.setenv("LLT_STREAM_BACKEND", "1")
    assert llm._use_builtin_client()
    monkeypatch.delenv("LLT_STREAM_BACKEND")
    assert not llm._use_builtin_client()


def test_patched_stages_call_still_intercepts(monkeypatch):
    monkeypatch.delenv("LOCAL_LLM_PATH", raising=False)
    sentinel = llm.LLMResult(text="fake", role="r", model="m", seconds=0.0)
    monkeypatch.setattr(stages, "call", lambda spec, prompt, **k: sentinel)
    assert LocalHelperBackend().call(_spec(), "x") is sentinel


def test_names_importable():
    from llt.llm import LLMResult, LocalLLMError, _budget, call, parse_json  # noqa: F401
    assert callable(resolve_default_backend)
