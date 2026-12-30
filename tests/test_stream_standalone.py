"""StreamBackend with its built-in client: no helper file, fake local servers only."""

from __future__ import annotations

import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.config import StageSpec  # noqa: E402
from llt.llm import LocalLLMError  # noqa: E402
from llt.stream_backend import StreamBackend  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    seen: list = []
    reply = ["hello ", "world"]

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        type(self).seen.append((self.path, json.loads(self.rfile.read(n))))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece in type(self).reply:
            data = json.dumps({"choices": [{"text": piece, "delta": {"content": piece}}]})
            self.wfile.write(f"data: {data}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


@pytest.fixture()
def server(monkeypatch):
    monkeypatch.delenv("LOCAL_LLM_PATH", raising=False)
    monkeypatch.delenv("LOCAL_LLM_ENDPOINT", raising=False)
    _Handler.seen = []
    _Handler.reply = ["hello ", "world"]
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()
    srv.server_close()


def _spec(model="plain/model"):
    return StageSpec(name="build", model=model, role="codegen", max_tokens=100)


def test_known_format_uses_completions_without_helper(server):
    res = StreamBackend(endpoint=server).call(_spec("recursivesi/flint"), "hi", system="sys")
    path, body = _Handler.seen[0]
    assert path == "/v1/completions"
    assert "prompt" in body and "messages" not in body
    assert res.text == "hello world"


def test_unknown_model_uses_chat_completions(server):
    StreamBackend(endpoint=server).call(_spec(), "do it", system="be brief")
    path, body = _Handler.seen[0]
    assert path == "/v1/chat/completions"
    assert body["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "do it"},
    ]
    assert "prompt" not in body


def test_chat_prefill_sent_in_user_message_and_joined(server):
    res = StreamBackend(endpoint=server).call(_spec(), "go", prefill="=== FILE: a ===\n")
    _, body = _Handler.seen[0]
    assert body["messages"][-1]["content"] == "go=== FILE: a ===\n"
    assert res.text == "=== FILE: a ===\nhello world"


def test_chat_prefill_not_doubled_when_reply_repeats_it(server):
    _Handler.reply = ["=== FILE: a ===\n", "body"]
    res = StreamBackend(endpoint=server).call(_spec(), "go", prefill="=== FILE: a ===\n")
    assert res.text == "=== FILE: a ===\nbody"


def test_endpoint_comes_from_environment(server, monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_ENDPOINT", server)
    StreamBackend().call(_spec(), "x")
    assert _Handler.seen


def test_default_endpoint_is_localhost_1234(monkeypatch):
    monkeypatch.delenv("LOCAL_LLM_ENDPOINT", raising=False)
    monkeypatch.delenv("LOCAL_LLM_PATH", raising=False)
    assert StreamBackend()._module().endpoint() == "http://localhost:1234/v1"


def test_missing_helper_file_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_LLM_PATH", str(tmp_path / "nope.py"))
    with pytest.raises(LocalLLMError, match="LOCAL_LLM_PATH"):
        StreamBackend(endpoint="http://127.0.0.1:9/v1").call(_spec(), "x")


def test_connection_refused_says_server_unavailable(monkeypatch):
    monkeypatch.delenv("LOCAL_LLM_PATH", raising=False)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(LocalLLMError, match="model server unavailable"):
        StreamBackend(endpoint=f"http://127.0.0.1:{port}/v1").call(_spec(), "x")


def test_nothing_written_outside_log_dir_without_helper(server, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    logs = tmp_path / "logs"
    StreamBackend(endpoint=server).call(_spec(), "x", log_dir=logs)
    made = {p.name for p in tmp_path.iterdir()}
    assert made == {"logs"}
