"""llt-10x-repair t19: end-to-end regression across every module and seam.

Two layers: clean imports in a fresh interpreter, and a simulated multi-attempt
Engine run driven by a fake ModelBackend (large pre-existing module takes the
auto-patch path, new module stays whole-file).
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
LLT_ROOT = TESTS_DIR.parent
REPO_ROOT = LLT_ROOT.parent
sys.path.insert(0, str(LLT_ROOT))
sys.path.insert(0, str(TESTS_DIR))

from llt import stages  # noqa: E402
from llt.llm import LLMResult  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from test_best_draft_and_stuck import _engine, _noop, _res, roster  # noqa: E402,F401

MODULES = [
    "llt.stream_guard", "llt.retry_policy", "llt.fault_localize", "llt.patch_focus",
    "llt.patch_ops", "llt.stream_backend",
]


def _env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(LLT_ROOT), str(REPO_ROOT), env.get("PYTHONPATH", "")])
    return env


# ---------------------------------------------------------------------------
# (1) clean imports
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mod", MODULES)
def test_module_imports_cleanly_in_fresh_subprocess(mod):
    proc = subprocess.run(
        [sys.executable, "-c", f"import importlib; importlib.import_module({mod!r})"],
        cwd=REPO_ROOT, env=_env(), capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]


# ---------------------------------------------------------------------------
# (2) simulated Engine runs
# ---------------------------------------------------------------------------

class FakeBackend:
    """Scripted ModelBackend: records every call, replies prefill + scripted text."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def call(self, spec, prompt, *, want_json=False, system=None, log_dir=None,
             prefill="", extra_stops=()):
        self.calls.append({"prompt": prompt, "prefill": prefill,
                           "stops": tuple(extra_stops), "temp": spec.temperature,
                           "system": system})
        text = self.replies[min(len(self.calls), len(self.replies)) - 1]
        return LLMResult(text=prefill + text, role="codegen", model="fake", seconds=0.01)


def _filler(n: int, pad: str = "padding padding padding") -> str:
    return "".join(f"\n\ndef filler_{i}(x):\n    return x + {i}  # {pad}\n" for i in range(n))


def _heavy(n: int) -> str:
    """n multi-line functions (~800 bytes each): a big file with few symbols."""
    body = "".join(f"    step_{k} = x * {k} + 1  # intermediate value number {k}\n"
                   for k in range(12))
    return "".join(f"\n\ndef heavy_{i}(x):\n{body}    return step_11 + {i}\n"
                   for i in range(n))


BIG_SRC = "def add(a, b):\n    return a - b\n" + _heavy(30)
FRESH_BAD = "def total(xs):\n    return sum(xs) + 1\n" + _filler(110, "pad pad")
FRESH_GOOD = "def total(xs):\n    return sum(xs)\n" + _filler(110, "pad pad")


def _drive(eng, roster, tmp_path, project, module):
    events = []
    eng.subscribe(events.append)

    async def go():
        run_id = eng.store.create_run("g", "demo", roster.policy)
        eng.status.run_id, eng.status.goal = run_id, "g"
        eng.project = project
        eng.log_dir = tmp_path / "logs"
        eng.store.add_chunks(run_id, [
            {"name": "c1", "module": module, "spec": "fix the add or total function",
             "acceptance": "spec test passes"}])
        eng.status.chunk_total = 1
        await eng.start_loop()

    asyncio.run(go())
    return events


def _hook_validate(monkeypatch):
    seen = []
    orig = stages.run_validate

    def spy(*a, **k):
        r = orig(*a, **k)
        seen.append(r)
        return r

    monkeypatch.setattr(stages, "run_validate", spy)
    return seen


def _no_review(monkeypatch):
    monkeypatch.setattr(stages, "run_review", lambda *a, **k: _res("review", True, "fix"))
    monkeypatch.setattr(stages, "is_self_explanatory", lambda d: False)


def test_large_preexisting_module_autopatches_heals_and_seals(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 3
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "bigmod.py").write_text(BIG_SRC, encoding="utf-8")
    (root / "test_bigmod.py").write_text(
        "from bigmod import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8")
    assert len(BIG_SRC.encode()) >= 20_000
    project = Project("demo", root=root, direct=True, allow_globs=("bigmod.py",),
                      verify_tests=("test_bigmod.py",), auto_patch_min_bytes=4096)
    fake = FakeBackend([
        # Attempt 1: SEARCH/REPLACE patch, arithmetically wrong (compile-clean draft kept for Attempt 2!).
        "def add(a, b):\n    return a - b\n=======\ndef add(a, b):\n    return a * b\n>>>>>>> REPLACE\n",
        # Attempt 2: SEARCH/REPLACE patch against kept Attempt 1 draft, correct.
        "def add(a, b):\n    return a * b\n=======\ndef add(a, b):\n    return a + b\n>>>>>>> REPLACE\n",
    ])
    eng.backend = fake
    _no_review(monkeypatch)
    verdicts = _hook_validate(monkeypatch)
    events = _drive(eng, roster, tmp_path, project, "bigmod.py")

    assert [e["kind"] for e in events if e["kind"] in ("chunk_sealed", "chunk_blocked")] \
        == ["chunk_sealed"]
    sealed = [e for e in events if e["kind"] == "chunk_sealed"][0]
    assert sealed["attempts"] == 2
    assert len(fake.calls) == 2
    for call in fake.calls:
        assert call["prefill"] == "<<<<<<< SEARCH\n", "auto-patch builds are prefilled with SEARCH/REPLACE"
        assert "=== END ===" not in call["stops"]
        assert "SYMBOL INDEX:" in call["prompt"]
        assert len(call["prompt"].encode()) < 15_000, len(call["prompt"].encode())

    # Attempt 1 failed on the read-only spec test, and was NOT blamed on debris.
    assert [v.ok for v in verdicts] == [False, True]
    assert verdicts[0].payload is None or not hasattr(verdicts[0].payload, "findings")
    assert "test_add" in verdicts[0].detail
    out = (root / "bigmod.py").read_text(encoding="utf-8")
    assert "def add(a, b):\n    return a + b\n" in out
    assert "return a * b" not in out
    assert "def heavy_29(x):" in out, "the rest of the module survives the patch"


def test_new_module_stays_whole_file_across_attempts(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 3
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "test_fresh.py").write_text(
        "from fresh import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n",
        encoding="utf-8")
    project = Project("demo", root=root, direct=True, allow_globs=("fresh.py",),
                      verify_tests=("test_fresh.py",), auto_patch_min_bytes=4096)
    fake = FakeBackend([
        "def total(xs):\n    return sum(xs) + 1\n" + _filler(110, "pad pad"),
        "def total(xs):\n    return sum(xs)\n" + _filler(110, "pad pad"),
    ])
    eng.backend = fake
    _no_review(monkeypatch)
    verdicts = _hook_validate(monkeypatch)
    events = _drive(eng, roster, tmp_path, project, "fresh.py")

    assert len(FRESH_BAD.encode()) >= 4096 and len(FRESH_GOOD.encode()) >= 4096
    assert not project.is_auto_patch_target("fresh.py"), "created by the loop, never patched"
    sealed = [e for e in events if e["kind"] == "chunk_sealed"]
    assert len(sealed) == 1 and sealed[0]["attempts"] == 2
    assert len(fake.calls) == 2
    for call in fake.calls:
        assert call["prefill"] == "=== FILE: fresh.py ===\n"
        assert "SYMBOL INDEX:" not in call["prompt"]
    assert [v.ok for v in verdicts] == [False, True]
    assert "return sum(xs)\n" in (root / "fresh.py").read_text(encoding="utf-8")


def test_new_module_switches_to_surgical_patch_after_passing_draft(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 3
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "test_partial.py").write_text(
        "from partial import total, bonus\n\n\ndef test_bonus():\n    assert bonus() == 10\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n",
        encoding="utf-8")
    project = Project("demo", root=root, direct=True, allow_globs=("partial.py",),
                      verify_tests=("test_partial.py",), auto_patch_min_bytes=4096)
    fake = FakeBackend([
        "def bonus():\n    return 10\n\ndef total(xs):\n    return sum(xs) + 1\n" + _filler(40, "pad"),
        "def total(xs):\n    return sum(xs) + 1\n=======\ndef total(xs):\n    return sum(xs)\n>>>>>>> REPLACE\n",
    ])
    eng.backend = fake
    _no_review(monkeypatch)
    verdicts = _hook_validate(monkeypatch)
    events = _drive(eng, roster, tmp_path, project, "partial.py")

    sealed = [e for e in events if e["kind"] == "chunk_sealed"]
    assert len(sealed) == 1 and sealed[0]["attempts"] == 2
    assert fake.calls[0]["prefill"] == "=== FILE: partial.py ===\n"
    assert fake.calls[1]["prefill"] == "<<<<<<< SEARCH\n"
    assert [v.ok for v in verdicts] == [False, True]
