"""End-to-end offline checks for the patch and runaway guards."""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.config import StageSpec  # noqa: E402
from llt.lang import PYTHON_PROFILE  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt.stream_backend import StreamBackend  # noqa: E402

MODULE = "pkg/mod.py"
SOURCE = (
    "def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n\n\n"
    "def gamma():\n    return 3\n\n\ndef delta():\n    return 4\n"
)
BLOCK = "<<<<<<< SEARCH\nold line\n=======\nnew line\n>>>>>>> REPLACE\n"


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
        try:
            for _ in range(2000):
                data = json.dumps({"choices": [{"text": BLOCK}]})
                self.wfile.write(f"data: {data}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.005)
        except (BrokenPipeError, ConnectionError, OSError):
            pass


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


def test_stream_patch_cap_and_runaway_abort(server):
    spec = StageSpec(name="build", model="recursivesi/flint", role="codegen", max_tokens=None)
    t0 = time.monotonic()
    res = StreamBackend(endpoint=server).call(spec, "patch", prefill="<<<<<<< SEARCH\n")
    assert time.monotonic() - t0 < 1.0
    assert _Handler.seen[0]["max_tokens"] == 4096
    assert res.no_content is True
    assert "patch runaway" in res.stderr


def _setup(tmp_path):
    target = tmp_path / MODULE
    target.parent.mkdir(parents=True)
    target.write_text(SOURCE, encoding="utf-8")
    project = Project("demo", root=tmp_path, direct=True, allow_globs=(MODULE,),
                      auto_patch_min_bytes=50, profile=PYTHON_PROFILE)
    return project, target


def _run(project, monkeypatch, reply):
    def fake_call(spec, prompt, **kw):
        return stages.LLMResult(text=reply, role="codegen", model="m", seconds=0.1)

    monkeypatch.setattr(stages, "call", fake_call)
    spans = stages._symbol_spans_for_profile(SOURCE, "python")
    chunk = SimpleNamespace(idx=1, name="c", spec="s", acceptance="a", module=MODULE)
    return stages._run_build_auto_patch(
        stages.StageSpec("build", "m", "codegen"), "goal", chunk, project, MODULE, spans)


def test_all_noop_patch_rejected_and_file_untouched(tmp_path, monkeypatch):
    project, target = _setup(tmp_path)
    reply = ("<<<<<<< SEARCH\ndef beta():\n    return 2\n=======\n"
             "def beta():\n    return 2\n>>>>>>> REPLACE\n")
    res = _run(project, monkeypatch, reply)
    assert res.ok is False
    assert target.read_text(encoding="utf-8") == SOURCE


def test_duplicate_toplevel_def_rejected_and_file_untouched(tmp_path, monkeypatch):
    project, target = _setup(tmp_path)
    reply = ("<<<<<<< SEARCH\ndef delta():\n    return 4\n=======\n"
             "def delta():\n    return 4\n\n\ndef alpha():\n    return 9\n>>>>>>> REPLACE\n")
    res = _run(project, monkeypatch, reply)
    assert res.ok is False
    assert "duplicate top-level definitions" in res.detail
    assert target.read_text(encoding="utf-8") == SOURCE


def test_valid_surgical_patch_is_written(tmp_path, monkeypatch):
    project, target = _setup(tmp_path)
    reply = "<<<<<<< SEARCH\n    return 2\n=======\n    return 22\n>>>>>>> REPLACE\n"
    res = _run(project, monkeypatch, reply)
    assert res.ok is True, res.detail
    text = target.read_text(encoding="utf-8")
    assert "return 22" in text and "return 1" in text
