"""``millterminal run-json``: the process protocol (see docs/protocol.md).

One JSON request on the first stdin line, JSON lines on stdout, nothing else on
stdout. Everything the engine or a child process prints goes to stderr, because
the real stdout is duplicated to a private descriptor and fd 1 is pointed at
stderr before anything runs.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from .protocol_rules import final_status, validate_request

EXIT = {"succeeded": 0, "failed": 1, "infeasible": 3, "unavailable": 4, "cancelled": 5}
_GLOB = re.compile(r"[*?\[]")
_SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "node_modules"}
_VERIFY_TIMEOUT_S = 900
_MAX_DRAFT_CHARS = 200_000
_MAX_NAMES = 6
_DEFAULT_ENDPOINT = "http://localhost:1234/v1"


class _Out:
    """Writes protocol lines to the real stdout, whatever else prints."""

    def __init__(self, fd: int):
        self._f = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        self._lock = threading.Lock()

    def line(self, obj: dict) -> None:
        with self._lock:
            self._f.write(json.dumps(obj, ensure_ascii=True) + "\n")
            self._f.flush()


def _text(ev: dict) -> str:
    for key in ("detail", "reason", "name", "stage", "action", "goal"):
        val = ev.get(key)
        if val:
            return re.sub(r"\s+", " ", str(val)).strip()[:300]
    return ""


def _snapshot(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in files:
            path = Path(dirpath) / name
            try:
                digest = hashlib.sha1(path.read_bytes()).hexdigest()
            except OSError:
                continue
            found[path.relative_to(root).as_posix()] = digest
    return found


def _changed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def _endpoint() -> str:
    return (os.environ.get("LOCAL_LLM_ENDPOINT") or _DEFAULT_ENDPOINT).rstrip("/")


def _probe(model: str) -> str:
    """Empty when the server answers and lists ``model``; else why not."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(_endpoint() + "/models", timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        status = getattr(exc, "code", None)
        if isinstance(status, int) and status >= 500:
            return f"model server error: HTTP {status}"
        if status is not None:
            return ""  # the server is there but has no listing route
        return f"model server not reachable: {type(exc).__name__}"
    ids = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict)]
    if model and ids and model not in ids:
        return f"model {model!r} is not listed by the server"
    return ""


def _kill_children() -> None:
    """Best effort: end every child of this process, with its descendants."""
    me = os.getpid()
    try:
        if os.name == "nt":
            ps = (f"Get-CimInstance Win32_Process -Filter 'ParentProcessId={me}' "
                  "| ForEach-Object { $_.ProcessId }")
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                               capture_output=True, text=True, timeout=10)
            for pid in r.stdout.split():
                if pid.isdigit():
                    subprocess.run(["taskkill", "/F", "/T", "/PID", pid],
                                   capture_output=True, timeout=10)
        else:
            r = subprocess.run(["pgrep", "-P", str(me)], capture_output=True,
                               text=True, timeout=10)
            for pid in r.stdout.split():
                subprocess.run(["pkill", "-9", "-g", pid], capture_output=True, timeout=10)
                subprocess.run(["kill", "-9", pid], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def _apply_model(roster, model: str):
    from .config import Roster

    data = copy.deepcopy(roster._data)
    for key in ("stages", "resident_pair"):
        for spec in (data.get(key) or {}).values():
            if isinstance(spec, dict) and spec.get("model") is not None:
                spec["model"] = model
    return Roster(data)


def _fixed_plan(goal: str, allowed: list[str]):
    """One chunk when every entry names a file; None means ask the planner."""
    files = [a.replace("\\", "/") for a in allowed]
    if any(_GLOB.search(f) for f in files):
        return None, ()
    plan = [{"name": f"write {files[0]}", "module": files[0], "spec": goal,
             "acceptance": "the read-only tests and the gate pass"}]
    return plan, (tuple(files) if len(files) > 1 else ())


def _read_cancel(loop, flag: asyncio.Event) -> None:
    for raw in sys.stdin.buffer:
        try:
            obj = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "cancel":
            loop.call_soon_threadsafe(flag.set)
            return


async def _race(coro, flag: asyncio.Event):
    """Await ``coro`` unless cancel arrives first. Returns (cancelled, value)."""
    task = asyncio.ensure_future(coro)
    waiter = asyncio.ensure_future(flag.wait())
    try:
        await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
    if task.done():
        return False, task.result()
    return True, None


def _load_draft(info) -> dict | None:
    """The engine's saved best draft as one JSON-ready object, or None."""
    if not isinstance(info, dict):
        return None
    try:
        files = {rel: (Path(info["dir"]) / rel).read_text(encoding="utf-8") for rel in info["files"]}
    except (OSError, UnicodeDecodeError):
        return None
    if sum(map(len, files.values())) > _MAX_DRAFT_CHARS:
        return None
    draft = {"files": files, "passed": info["passed"], "total": info["total"],
             "failing": list(info["failing"])}
    if info.get("review"):
        draft["review"] = info["review"]
    return draft


def _better_draft(new: dict, old: dict | None) -> bool:
    """More passing tests wins; on a tie, only a draft that adds a review replaces one without."""
    if not old:
        return True
    gain = new["passed"] - old.get("passed", 0)
    return gain > 0 or (gain == 0 and bool(new.get("review")) and not old.get("review"))


def _names(failing: list[str]) -> str:
    more = f" (+{len(failing) - _MAX_NAMES} more)" if len(failing) > _MAX_NAMES else ""
    return ", ".join(failing[:_MAX_NAMES]) + more


def _progress_text(draft: dict | None, detail: str) -> str:
    if draft:
        text = f"; best draft passes {draft['passed']} of {draft['total']} tests"
        return text + (f"; still failing: {_names(draft['failing'])}" if draft["failing"] else "")
    return f"; last error: {detail}" if detail else ""


def _seed(root: Path, req: dict) -> dict[str, str]:
    """Write the previous draft's files that are in scope and do not exist yet."""
    from .sandbox import in_globs

    draft = (req.get("previous") or {}).get("draft") or {}
    if not draft.get("passed"):
        return {}
    tests = {t.replace("\\", "/") for t in req.get("read_only_tests") or []}
    allowed = [a.replace("\\", "/") for a in req["allowed_files"]]
    base = root.resolve()
    seeded: dict[str, str] = {}
    for rel, text in (draft.get("files") or {}).items():
        rel = rel.replace("\\", "/")
        target = (base / rel).resolve()
        if rel in tests or not in_globs(rel, allowed) or base not in target.parents or target.exists():
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        except OSError:
            continue
        seeded[rel] = text
    return seeded


def _unseed(root: Path, seeded: dict[str, str]) -> None:
    """Take back seeded files this run did not change."""
    for rel, text in seeded.items():
        try:
            if (root / rel).read_text(encoding="utf-8") == text:
                (root / rel).unlink()
        except (OSError, UnicodeDecodeError):
            continue


def _retry_note(req: dict, seeded: dict[str, str]) -> str:
    previous = req.get("previous") or {}
    note = ""
    if (previous.get("summary") or "").strip():
        note = "\n\nThe previous attempt was rejected: " + previous["summary"].strip()[:2000]
    if seeded:
        draft = previous["draft"]
        note += (f"\n\nSTART FROM THE EARLIER DRAFT. {', '.join(sorted(seeded))} already holds it "
                 f"({draft.get('passed', 0)} of {draft.get('total', '?')} tests passed; still failing: "
                 f"{_names(draft.get('failing') or []) or 'unknown'}). Keep what passes and change only "
                 "what the failing tests need.")
        if draft.get("review", "").strip():
            note += "\n\nA reviewer read that draft and advised:\n" + draft["review"].strip()[:4000]
    return note


async def _build(req: dict, out: _Out, loop, note: str, extra: dict) -> tuple[str, str]:
    from .config import Roster
    from .llm import LocalLLMError
    from .engine import Engine
    from .modelctl import ModelControl
    from .procutil import run_bounded
    from .sandbox import Project, slug
    from .stages import InfeasibleGoal
    from .state import Store
    from .user_paths import resolve_paths

    worktree = Path(req["worktree"])
    goal = req["goal"].strip()
    allowed = [a.replace("\\", "/") for a in req["allowed_files"]]
    tests = [t.replace("\\", "/") for t in req.get("read_only_tests") or []]
    verify = list(req.get("verify") or [])
    if not worktree.is_absolute() or not worktree.is_dir():
        return "failed", "worktree must be an existing absolute folder"

    roster = Roster.load()
    model = (req.get("model") or "").strip()
    if model:
        roster = _apply_model(roster, model)
    wanted = model or next(iter(roster.distinct_models()), "")
    why = _probe(wanted)
    if why:
        return "unavailable", why

    paths = resolve_paths(sys.platform, dict(os.environ), str(Path.home()))
    name = slug(goal)
    log_dir = Path(paths["logs"]) / f"{name}-{int(time.time())}"
    store = Store(Path(paths["db"]))
    plan, atomic = _fixed_plan(goal, allowed)
    project = Project(name, root=worktree, direct=True, allow_globs=allowed,
                      verify_tests=tests, quarantine_enabled=False,
                      atomic_chunk_files=atomic)
    engine = Engine(roster=roster, store=store, modelctl=ModelControl(roster, lms_bin=""),
                    keep_paths=True, fixed_plan=plan)
    notes = {"blocked": "", "error": "", "detail": ""}

    def show(ev: dict) -> None:
        kind = str(ev.get("kind", ""))
        if kind == "chunk_blocked" and ev.get("reason"):
            notes["blocked"] = _text({"detail": ev["reason"]})
            notes["detail"] = _text({"detail": ev.get("detail")})
            draft = _load_draft(ev.get("best_draft"))
            if draft and _better_draft(draft, extra.get("draft")):
                extra["draft"] = draft
        if kind == "stage_error":
            notes["error"] = _text(ev)
        out.line({"type": "event", "kind": kind, "text": _text(ev)})

    engine.subscribe(show)
    flag = asyncio.Event()
    threading.Thread(target=_read_cancel, args=(loop, flag), daemon=True).start()
    try:
        try:
            cancelled, _ = await _race(engine.start(goal + note, project_name=name, project=project,
                                                    log_dir=log_dir), flag)
        except InfeasibleGoal as exc:
            return "infeasible", str(exc)[:300] or "the planner refused the goal"
        except LocalLLMError as exc:
            if str(exc).startswith("planning failed"):
                return "failed", str(exc)[:300]
            return "unavailable", str(exc)[:300]
        if cancelled:
            return "cancelled", "cancelled during planning"
        cancelled, _ = await _race(engine.start_loop(), flag)
        if cancelled:
            engine.stop()
            return "cancelled", "cancelled by the caller"
        prog = engine.store.progress(engine.status.run_id or 0)
        sealed, blocked, total = prog["sealed"], prog["blocked"], prog["total"]
        status = final_status(False, False, False, sealed, blocked)
        if status == "succeeded":
            summary = f"{sealed} of {total} chunk(s) passed the gate"
            if verify:
                try:
                    r = await asyncio.to_thread(run_bounded, verify, str(worktree),
                                                _VERIFY_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    return "failed", "verify timed out"
                except OSError as exc:
                    return "failed", f"verify could not start: {exc}"[:300]
                if r.returncode != 0:
                    tail = _text({"detail": (r.stdout + " " + r.stderr)[-300:]})
                    return "failed", f"verify exited {r.returncode}: {tail}"
                summary += "; verify passed"
            return "succeeded", summary
        gone = _probe(wanted)
        if gone and notes["error"]:
            return "unavailable", gone
        reason = notes["blocked"] or notes["error"] or "no chunk passed the gate"
        reason += _progress_text(extra.get("draft"), notes["detail"])
        return "failed", f"{sealed} of {total} chunk(s) passed; {reason}"[:900]
    finally:
        engine.shutdown(free_vram=False)


async def _run(req: dict, out: _Out, loop, extra: dict) -> tuple[str, str, list[str]]:
    root = Path(req["worktree"])
    if not root.is_absolute() or not root.is_dir():
        return "failed", "worktree must be an existing absolute folder", []
    before = _snapshot(root)
    seeded = _seed(root, req)
    if seeded:
        extra["draft"] = req["previous"]["draft"]
    status = "failed"
    try:
        status, summary = await _build(req, out, loop, _retry_note(req, seeded), extra)
    finally:
        if status != "succeeded":
            _unseed(root, seeded)
    return status, summary, _changed(before, _snapshot(root))


def main(argv: list[str] | None = None) -> int:
    out = _Out(os.dup(1))
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    first = sys.stdin.buffer.readline().decode("utf-8", "replace")
    try:
        req = json.loads(first)
    except ValueError:
        req = None
        errors = ["request must be one JSON object on the first line"]
    else:
        errors = validate_request(req)

    extra: dict = {}

    def finish(status: str, summary: str, files: list[str]) -> int:
        draft = {"draft": extra["draft"]} if status == "failed" and extra.get("draft") else {}
        out.line({"type": "result", "protocol": 1, "status": status,
                  "summary": summary, "changed_files": files, **draft})
        return EXIT[status]

    if errors:
        return finish("failed", "; ".join(errors)[:300], [])

    loop = asyncio.new_event_loop()
    try:
        status, summary, files = loop.run_until_complete(_run(req, out, loop, extra))
    except Exception as exc:  # noqa: BLE001
        status, summary, files = "failed", f"{type(exc).__name__}: {exc}"[:300], []
    code = finish(status, summary, files)
    if status == "cancelled":
        # A stage may be blocked in a socket read that cannot be interrupted.
        _kill_children()
    # The cancel reader may still be blocked on an open stdin. A normal interpreter
    # shutdown then crashes on the stdin lock and replaces the exit code.
    sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
