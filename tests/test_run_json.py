"""``millterminal run-json`` as a real subprocess against a fake model server."""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GOOD = "=== FILE: calc.py ===\ndef add(a, b):\n    return a + b\n"
BAD = "=== FILE: calc.py ===\ndef add(a, b):\n    return a - b\n"
SPEC = ("from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
        "    assert add(0, 0) == 0\n")


class Fake:
    def __init__(self, reply=GOOD, slow=False, models=("m1",), models_status=200):
        self.reply, self.slow, self.models = reply, slow, list(models)
        self.models_status = models_status
        self.posts = threading.Event()
        self.bodies = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith("/models") and fake.models_status != 200:
                    self.send_response(fake.models_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path.endswith("/models"):
                    raw = json.dumps({"data": [{"id": m} for m in fake.models]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                fake.bodies.append(
                    self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
                fake.posts.set()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    if fake.slow:
                        self.wfile.write(b'data: {"choices":[{"text":"x"}]}\n\n')
                        self.wfile.flush()
                        time.sleep(40)
                        return
                    body = {"choices": [{"text": fake.reply}]}
                    self.wfile.write(b"data: " + json.dumps(body).encode() + b"\n\n")
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/v1"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def fake():
    made = []

    def make(**kw):
        f = Fake(**kw)
        made.append(f)
        return f

    yield make
    for f in made:
        f.close()


@pytest.fixture
def wt(tmp_path):
    root = tmp_path / "wt"
    root.mkdir()
    (root / "test_calc.py").write_text(SPEC, encoding="utf-8")
    return root


def _env(tmp_path, url):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("LLT_", "LOCAL_LLM", "MILLTERMINAL"))}
    env.update(MILLTERMINAL_HOME=str(tmp_path / "home"), LOCAL_LLM_ENDPOINT=url,
               LLT_MODEL="m1", PYTHONIOENCODING="utf-8")
    return env


def _start(tmp_path, url):
    return subprocess.Popen(
        [sys.executable, "-m", "llt", "run-json"], cwd=ROOT, env=_env(tmp_path, url),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _request(wt, **kw):
    req = {"protocol": 1, "goal": "write add(a, b) in calc.py", "worktree": str(wt),
           "allowed_files": ["calc.py"], "read_only_tests": ["test_calc.py"]}
    req.update(kw)
    return req


def _run(tmp_path, url, req, close=True):
    proc = _start(tmp_path, url)
    payload = req if isinstance(req, str) else json.dumps(req)
    out, err = proc.communicate((payload + "\n").encode(), timeout=180)
    lines = out.decode().splitlines()
    parsed = [json.loads(line) for line in lines]  # every line must be JSON
    assert parsed, err.decode()
    assert [p["type"] for p in parsed[:-1]] == ["event"] * (len(parsed) - 1)
    assert parsed[-1]["type"] == "result"
    assert parsed[-1]["protocol"] == 1
    return proc.returncode, parsed[:-1], parsed[-1]


def test_succeeded(tmp_path, wt, fake):
    code, events, res = _run(tmp_path, fake().url, _request(wt))
    assert (code, res["status"]) == (0, "succeeded"), res
    assert res["changed_files"] == ["calc.py"]
    assert "return a + b" in (wt / "calc.py").read_text(encoding="utf-8")
    assert events and all({"kind", "text"} <= set(e) for e in events)
    assert (tmp_path / "home").is_dir()
    assert not (wt / "state.db").exists() and not list(wt.glob("*.db"))


def test_succeeded_with_verify_run_without_a_shell(tmp_path, wt, fake):
    verify = [sys.executable, "-c", "import sys; sys.exit(0 if sys.argv[1] == 'a & b' else 9)",
              "a & b"]
    code, _, res = _run(tmp_path, fake().url, _request(wt, verify=verify))
    assert (code, res["status"]) == (0, "succeeded"), res
    assert "verify passed" in res["summary"]


def test_verify_failing_after_the_gate_passed(tmp_path, wt, fake):
    verify = [sys.executable, "-c", "raise SystemExit(7)"]
    code, _, res = _run(tmp_path, fake().url, _request(wt, verify=verify))
    assert (code, res["status"]) == (1, "failed")
    assert "verify exited 7" in res["summary"]
    assert (wt / "calc.py").is_file()
    assert res["changed_files"] == ["calc.py"]


def test_failed_when_the_gate_never_passes(tmp_path, wt, fake):
    code, _, res = _run(tmp_path, fake(reply=BAD).url, _request(wt))
    assert (code, res["status"]) == (1, "failed"), res


def test_invalid_request(tmp_path, wt, fake):
    code, events, res = _run(tmp_path, fake().url, _request(wt, bogus=1, protocol=2))
    assert (code, res["status"], events) == (1, "failed", [])
    assert "protocol must be 1" in res["summary"]
    assert "unknown field: bogus" in res["summary"]


def test_request_that_is_not_json(tmp_path, fake):
    code, _, res = _run(tmp_path, fake().url, "not json")
    assert (code, res["status"]) == (1, "failed")


def test_write_outside_allowed_files_leaves_it_unchanged(tmp_path, wt, fake):
    (wt / "other.py").write_text("KEEP = 1\n", encoding="utf-8")
    reply = "=== FILE: other.py ===\nKEEP = 2\n"
    code, _, res = _run(tmp_path, fake(reply=reply).url, _request(wt))
    assert (code, res["status"]) == (1, "failed")
    assert (wt / "other.py").read_text(encoding="utf-8") == "KEEP = 1\n"
    assert "other.py" not in res["changed_files"]
    assert not (wt / "calc.py").exists()


def test_infeasible(tmp_path, wt, fake):
    reply = json.dumps({"infeasible": "needs the network"})
    req = _request(wt, allowed_files=["*.py"])
    code, _, res = _run(tmp_path, fake(reply=reply).url, req)
    assert (code, res["status"]) == (3, "infeasible"), res


def test_unavailable_when_no_server(tmp_path, wt):
    code, _, res = _run(tmp_path, "http://127.0.0.1:9/v1", _request(wt))
    assert (code, res["status"]) == (4, "unavailable"), res


def test_unavailable_when_the_model_is_not_listed(tmp_path, wt, fake):
    code, _, res = _run(tmp_path, fake(models=("other",)).url, _request(wt))
    assert (code, res["status"]) == (4, "unavailable"), res


@pytest.mark.parametrize("status", [500, 503])
def test_unavailable_when_the_models_probe_returns_5xx(tmp_path, wt, fake, status):
    code, _, res = _run(tmp_path, fake(models_status=status).url, _request(wt))
    assert (code, res["status"]) == (4, "unavailable"), res


def test_models_probe_404_is_not_unavailable(tmp_path, wt, fake):
    code, _, res = _run(tmp_path, fake(models_status=404).url, _request(wt))
    assert res["status"] != "unavailable", res


def _mentioning(text):
    if os.name == "nt":
        ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*"
              + text.replace("'", "''")
              + "*' -and $_.CommandLine -notlike '*Get-CimInstance*' } | ForEach-Object { $_.ProcessId }")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=60)
        return [p for p in r.stdout.split() if p.isdigit()]
    r = subprocess.run(["pgrep", "-f", text], capture_output=True, text=True)
    return r.stdout.split()


def test_cancel_during_a_slow_reply(tmp_path, wt, fake):
    f = fake(slow=True)
    proc = _start(tmp_path, f.url)
    proc.stdin.write((json.dumps(_request(wt)) + "\n").encode())
    proc.stdin.flush()
    assert f.posts.wait(60), "the model was never called"
    started = time.monotonic()
    proc.stdin.write(b'{"type": "cancel"}\n')
    proc.stdin.flush()
    out, _ = proc.communicate(timeout=15)
    assert time.monotonic() - started < 15
    lines = [json.loads(x) for x in out.decode().splitlines()]
    assert lines[-1]["status"] == "cancelled"
    assert [x["type"] for x in lines[:-1]] == ["event"] * (len(lines) - 1)
    assert proc.returncode == 5
    assert _mentioning(str(wt)) == []


def test_closing_stdin_is_not_a_cancel(tmp_path, wt, fake):
    code, _, res = _run(tmp_path, fake().url, _request(wt))
    assert res["status"] == "succeeded" and code == 0


def test_exit_code_when_the_caller_keeps_stdin_open(tmp_path, wt, fake):
    """A caller that may still cancel leaves stdin open; exit must stay clean."""
    proc = _start(tmp_path, fake().url)
    try:
        proc.stdin.write((json.dumps(_request(wt)) + "\n").encode())
        proc.stdin.flush()
        code = proc.wait(timeout=60)
        last = json.loads(proc.stdout.read().decode().splitlines()[-1])
        err = proc.stderr.read().decode()
    finally:
        proc.kill()
        proc.communicate()
    assert last["status"] == "succeeded", last
    assert code == 0, err


TWO = ("import pytest\n\nfrom calc import add\n\n\ndef test_zero():\n    assert add(0, 0) == 0\n\n\n"
       "@pytest.mark.parametrize('a', [1], ids=['one two'])\ndef test_add(a):\n"
       "    assert add(a, 2) == 3\n")
DRAFT = {"files": {"calc.py": "def add(a, b):\n    return a - b  # draft-marker\n"},
         "passed": 1, "total": 2, "failing": ["test_calc.py::test_add[one two]"]}


def test_failed_result_carries_the_draft_and_names_the_failing_test(tmp_path, wt, fake):
    (wt / "test_calc.py").write_text(TWO, encoding="utf-8")
    code, _, res = _run(tmp_path, fake(reply=BAD).url, _request(wt))
    assert (code, res["status"]) == (1, "failed"), res
    assert res["draft"]["files"] == {"calc.py": "def add(a, b):\n    return a - b\n"}
    assert (res["draft"]["passed"], res["draft"]["total"]) == (1, 2)
    assert res["draft"]["failing"] == ["test_calc.py::test_add[one two]"]
    assert "1 of 2 tests" in res["summary"] and "test_add[one two]" in res["summary"]
    assert not (wt / "calc.py").exists()


def test_failed_result_carries_the_review_of_its_draft(tmp_path, wt, fake):
    (wt / "test_calc.py").write_text(TWO, encoding="utf-8")
    _, _, res = _run(tmp_path, fake(reply=BAD).url, _request(wt))
    assert res["draft"].get("review", "").strip(), res


def test_retry_prompt_includes_the_last_review(tmp_path, wt, fake):
    (wt / "test_calc.py").write_text(TWO, encoding="utf-8")
    f = fake()
    req = _request(wt, previous={"summary": "x", "draft": {**DRAFT, "review": "review-marker"}})
    _run(tmp_path, f.url, req)
    assert "review-marker" in f.bodies[0]


def test_retry_starts_from_the_previous_draft(tmp_path, wt, fake):
    (wt / "test_calc.py").write_text(TWO, encoding="utf-8")
    f = fake()
    req = _request(wt, previous={"summary": "why-marker", "draft": DRAFT})
    code, _, res = _run(tmp_path, f.url, req)
    assert (code, res["status"]) == (0, "succeeded"), res
    assert res["changed_files"] == ["calc.py"]
    assert "draft-marker" in f.bodies[0] and "why-marker" in f.bodies[0]
    assert "test_add[one two]" in f.bodies[0]


def test_failed_retry_removes_the_draft_and_returns_the_best_one(tmp_path, wt, fake):
    (wt / "test_calc.py").write_text(TWO, encoding="utf-8")
    req = _request(wt, previous={"summary": "x", "draft": {**DRAFT, "review": "advice"}})
    code, _, res = _run(tmp_path, fake(reply=BAD).url, req)
    assert (code, res["status"]) == (1, "failed"), res
    assert not (wt / "calc.py").exists() and res["changed_files"] == []
    assert res["draft"]["files"] == DRAFT["files"]


def test_draft_never_replaces_existing_files_tests_or_files_out_of_scope(tmp_path, wt, fake):
    (wt / "calc.py").write_text("KEEP = 1\n", encoding="utf-8")
    spec = (wt / "test_calc.py").read_text(encoding="utf-8")
    draft = {**DRAFT, "files": {"calc.py": "X = 1\n", "test_calc.py": "X = 1\n", "other.py": "X = 1\n"}}
    code, _, res = _run(tmp_path, fake(reply=BAD).url,
                        _request(wt, previous={"summary": "x", "draft": draft}))
    assert res["status"] == "failed"
    assert (wt / "calc.py").read_text(encoding="utf-8") == "KEEP = 1\n"
    assert (wt / "test_calc.py").read_text(encoding="utf-8") == spec
    assert not (wt / "other.py").exists()
