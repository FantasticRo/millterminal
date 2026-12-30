"""A stranger's path: clone, install into a new venv, run doctor and the example.

Everything runs in tmp_path with empty home and app-data folders and with every
setting variable removed. Packages must be downloadable; if they are not, the
test fails with that reason instead of skipping.
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MODEL = "local-model"  # the id the shipped roster asks for


class FakeServer:
    """Lists one model and answers every completion with one reply."""

    def __init__(self, reply):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith("/models") and "/api/v0" not in self.path:
                    raw = json.dumps({"data": [{"id": MODEL}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                body = {"choices": [{"text": outer.reply}]}
                try:
                    self.wfile.write(b"data: " + json.dumps(body).encode() + b"\n\n")
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.reply = reply
        self.closed = False
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/v1"

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.srv.shutdown()
        self.srv.server_close()


def _clean_env(home, appdata, endpoint=None):
    drop = ("PYTHONPATH", "LOCAL_LLM", "LLT_", "MILLTERMINAL", "VIRTUAL_ENV", "XDG_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(appdata),
               APPDATA=str(appdata), XDG_DATA_HOME=str(appdata),
               PYTHONIOENCODING="utf-8")
    if endpoint:
        env["LOCAL_LLM_ENDPOINT"] = endpoint
    return env


def _run(cmd, env, cwd, timeout=600, **kw):
    return subprocess.run([str(c) for c in cmd], env=env, cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, **kw)


def _git_status(clone):
    out = _run(["git", "status", "--porcelain"], os.environ, clone).stdout
    return [line[3:].strip() for line in out.splitlines()]


def _tree(path):
    return sorted(str(p.relative_to(path)) for p in Path(path).rglob("*"))


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    base = tmp_path_factory.mktemp("clean_clone")
    home, appdata, work = base / "home", base / "appdata", base / "work"
    for d in (home, appdata, work):
        d.mkdir()
    env = _clean_env(home, appdata)

    clone = base / "clone"
    res = _run(["git", "clone", "--quiet", ROOT, clone], os.environ, work, timeout=300)
    assert res.returncode == 0, f"git clone failed: {res.stderr}"

    venv = base / "venv"
    res = _run([sys.executable, "-m", "venv", venv], env, work, timeout=300)
    assert res.returncode == 0, f"venv creation failed: {res.stderr}"
    bindir = venv / ("Scripts" if os.name == "nt" else "bin")
    py = bindir / ("python.exe" if os.name == "nt" else "python")
    res = _run([py, "-m", "pip", "install", "--disable-pip-version-check",
                "--no-input", clone], env, work, timeout=900)
    if res.returncode != 0:
        pytest.fail("could not install the clone (packages may not be downloadable): "
                    + (res.stderr or res.stdout)[-1500:])
    cmd = bindir / ("millterminal.exe" if os.name == "nt" else "millterminal")
    assert cmd.exists(), "pip did not create the millterminal command"
    return {"base": base, "home": home, "appdata": appdata, "work": work,
            "clone": clone, "py": py, "cmd": cmd}


@pytest.fixture
def server(setup):
    calc = (ROOT / "examples" / "calc" / "calc.py").read_text(encoding="utf-8")
    fixed = calc.replace("len(values) + 1", "len(values)")
    assert fixed != calc, "the example no longer has the expected bug"
    srv = FakeServer("=== FILE: calc.py ===\n" + fixed)
    yield srv
    srv.close()


def _request(setup):
    example = setup["clone"] / "examples" / "calc"
    req = json.loads((example / "request.json").read_text(encoding="utf-8"))
    req["worktree"] = str(example)
    req["verify"] = [str(setup["py"]), "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"]
    return req


def _run_json(setup, endpoint):
    env = _clean_env(setup["home"], setup["appdata"], endpoint)
    res = _run([setup["cmd"], "run-json"], env, setup["work"], timeout=300,
               input=json.dumps(_request(setup)) + "\n")
    lines = [json.loads(line) for line in res.stdout.splitlines() if line.strip()]
    assert lines, res.stderr
    assert lines[-1]["type"] == "result", lines[-1]
    return res.returncode, lines[-1]


def test_clean_clone_end_to_end(setup, server):
    clone, home, appdata = setup["clone"], setup["home"], setup["appdata"]
    example = clone / "examples" / "calc"

    before = _run([setup["py"], "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"],
                  _clean_env(home, appdata), example)
    assert before.returncode != 0, "the example must fail before the fix"
    assert _git_status(clone) == []

    env = _clean_env(home, appdata, server.url)
    doc = _run([setup["cmd"], "doctor"], env, setup["work"], timeout=120)
    assert doc.returncode == 0, doc.stdout + doc.stderr
    assert "fail" not in " ".join(
        line.split()[0] for line in doc.stdout.splitlines() if line.strip()), doc.stdout

    code, result = _run_json(setup, server.url)
    assert (code, result["status"]) == (0, "succeeded"), result
    assert result["changed_files"] == ["calc.py"]
    assert _git_status(clone) == ["examples/calc/calc.py"]
    after = _run([setup["py"], "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"],
                 _clean_env(home, appdata), example)
    assert after.returncode == 0, after.stdout

    # State went only under the temporary app-data folder.
    assert (appdata / "millterminal").is_dir()
    assert not [p for p in _tree(home) if "millterminal" in p.lower()]


def test_server_stopped_reports_unavailable(setup, server):
    server.close()
    code, result = _run_json(setup, server.url)
    assert result["status"] == "unavailable", result
    assert code == 4
    assert _git_status(setup["clone"]) in ([], ["examples/calc/calc.py"])
