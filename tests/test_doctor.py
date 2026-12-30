"""Doctor tests against fake local servers."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from llt import doctor


def _serve(routes):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = routes.get(self.path)
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def env(tmp_path):
    return {"MILLTERMINAL_HOME": str(tmp_path / "home"), "LLT_MODEL": "m1"}


def _run(srv, env, capsys):
    url = f"http://127.0.0.1:{srv.server_port}/v1"
    code = doctor.main(["--endpoint", url])
    return code, capsys.readouterr().out.splitlines()


def _models(ids):
    return {"data": [{"id": i} for i in ids]}


def _lms(ctx):
    return {"data": [{"id": "m1", "loaded_context_length": ctx}]}


@pytest.fixture
def serve():
    servers = []

    def make(routes):
        s = _serve(routes)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def _apply(monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)


def test_healthy(serve, env, monkeypatch, capsys):
    _apply(monkeypatch, env)
    srv = serve({"/v1/models": _models(["m1"]), "/api/v0/models": _lms(16384)})
    code, lines = _run(srv, env, capsys)
    assert code == 0
    assert len(lines) == 5
    assert all(l.startswith("ok") for l in lines)


def test_missing_model(serve, env, monkeypatch, capsys):
    _apply(monkeypatch, env)
    srv = serve({"/v1/models": _models(["other"]), "/api/v0/models": _lms(16384)})
    code, lines = _run(srv, env, capsys)
    assert code == 1
    bad = [l for l in lines if l.startswith("fail")]
    assert len(bad) == 1 and "model" in bad[0] and "Fix:" in bad[0]


def test_small_context(serve, env, monkeypatch, capsys):
    _apply(monkeypatch, env)
    srv = serve({"/v1/models": _models(["m1"]), "/api/v0/models": _lms(2048)})
    code, lines = _run(srv, env, capsys)
    assert code == 1
    bad = [l for l in lines if l.startswith("fail")]
    assert len(bad) == 1 and "context" in bad[0] and "Fix:" in bad[0]


def test_no_lm_studio_route(serve, env, monkeypatch, capsys):
    _apply(monkeypatch, env)
    srv = serve({"/v1/models": _models(["m1"])})
    code, lines = _run(srv, env, capsys)
    assert code == 0
    warn = [l for l in lines if l.startswith("warn")]
    assert len(warn) == 1 and "context" in warn[0] and "could not be read" in warn[0]


def test_no_server(serve, env, monkeypatch, capsys):
    _apply(monkeypatch, env)
    srv = serve({})
    url = f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()
    srv.server_close()
    code = doctor.main(["--endpoint", url])
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    bad = [l for l in lines if l.startswith("fail")]
    assert len(bad) == 1 and "server" in bad[0] and "Fix:" in bad[0]
    assert len(lines) == 5


def test_dispatch_from_cli(serve, env, monkeypatch, capsys):
    from llt import cli

    _apply(monkeypatch, env)
    srv = serve({"/v1/models": _models(["m1"]), "/api/v0/models": _lms(16384)})
    code = cli.main(["doctor", "--endpoint", f"http://127.0.0.1:{srv.server_port}/v1"])
    assert code == 0
