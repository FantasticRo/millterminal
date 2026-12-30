#!/usr/bin/env python3
"""Engine(fixed_plan=...) skips the model planner; the reviewer is told the jail.

WHY (2026-11-19). An E1 kanban card (spec test fixed, one module to write) was
split by the model planner into 2+ chunks, and every chunk is validated against
the whole spec test, so chunk 1 could never pass. The kanban adapter now hands
the engine a one-chunk plan for those cards. Separately, the review stage
prescribed edits to files outside the card's touch (flint trial
project-g/t07), so its failure prompt now names what the builder may write.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llt import stages  # noqa: E402
from llt.config import Roster  # noqa: E402
from llt.modelctl import ModelControl  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt.state import Store  # noqa: E402


ONE_CHUNK = [{"name": "whole module", "module": "pkg/mod.py",
              "spec": "Write the complete pkg/mod.py", "acceptance": "tests pass"}]


@pytest.fixture
def roster() -> Roster:
    return Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")


async def _noop(*a, **k) -> float:
    return 0.0


def _engine(tmp_path, monkeypatch, roster, **kw):
    from llt import engine as engine_mod
    monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
    eng = engine_mod.Engine(roster=roster, store=Store(tmp_path / "state.db"),
                            modelctl=ModelControl(roster, lms_bin=""), **kw)
    monkeypatch.setattr(eng, "_ensure_model", _noop)
    return eng


def _jail(tmp_path) -> Project:
    return Project("card", root=tmp_path / "repo", direct=True,
                   allow_globs=["pkg/mod.py"], verify_tests=["pkg/test_mod.py"],
                   quarantine_enabled=False)


def test_fixed_plan_skips_the_model_planner(tmp_path, monkeypatch, roster):
    def boom(*a, **k):
        raise AssertionError("run_plan must not be called with a fixed plan")
    monkeypatch.setattr(stages, "run_plan", boom)
    eng = _engine(tmp_path, monkeypatch, roster, fixed_plan=ONE_CHUNK)

    run_id = asyncio.run(eng.start("goal", project_name="card",
                                   project=_jail(tmp_path), log_dir=tmp_path / "logs"))

    chunks = eng.store.chunks(run_id)
    assert [(c.name, c.module) for c in chunks] == [("whole module", "pkg/mod.py")]
    assert eng.status.chunk_total == 1
    assert eng.status.state == "paused"


def test_fixed_plan_is_copied_not_aliased(tmp_path, monkeypatch, roster):
    plan = [dict(ONE_CHUNK[0])]
    eng = _engine(tmp_path, monkeypatch, roster, fixed_plan=plan)
    plan[0]["module"] = "other.py"
    assert eng.fixed_plan[0]["module"] == "pkg/mod.py"


def test_no_fixed_plan_still_calls_the_planner(tmp_path, monkeypatch, roster):
    calls = []

    def fake_plan(*a, **k):
        calls.append(1)
        return stages.StageResult("plan", True, "ok", 0.0, "fake", payload=[
            {"name": "a", "module": "pkg/mod.py", "spec": "s", "acceptance": "x"},
            {"name": "b", "module": "pkg/mod.py", "spec": "s", "acceptance": "x"},
        ])
    monkeypatch.setattr(stages, "run_plan", fake_plan)
    eng = _engine(tmp_path, monkeypatch, roster)

    run_id = asyncio.run(eng.start("goal", project_name="card",
                                   project=_jail(tmp_path), log_dir=tmp_path / "logs"))

    assert calls == [1]
    assert [c.name for c in eng.store.chunks(run_id)] == ["a", "b"]


def test_writable_block_names_the_module_and_the_read_only_tests(tmp_path):
    chunk = type("C", (), {"module": "pkg/mod.py"})()
    text = stages.writable_block(_jail(tmp_path), chunk)
    assert "WHAT THE BUILDER CAN CHANGE" in text
    assert "The builder rewrites ONLY: pkg/mod.py." in text
    assert "including the spec tests pkg/test_mod.py" in text
    assert "INSIDE pkg/mod.py" in text


def test_writable_block_is_empty_for_a_native_workspace(tmp_path):
    chunk = type("C", (), {"module": "x.py"})()
    assert stages.writable_block(Project("demo", root=tmp_path / "ws"), chunk) == ""


class _Backend:
    def __init__(self):
        self.prompts = []

    def call(self, spec, prompt, **kw):
        self.prompts.append(prompt)
        return stages.LLMResult(text="root cause", seconds=0.0, model="fake", role="chunkdiag")


def _review(project, ok):
    chunk = type("C", (), {"name": "c", "spec": "s", "acceptance": "a",
                           "module": "pkg/mod.py"})()
    backend = _Backend()
    spec = stages.StageSpec(name="review", model="fake", role="chunkdiag")
    validation = stages.StageResult("validate", ok, "pytest exited 1", 0.0, "fake")
    stages.run_review(spec, chunk, project, validation, backend=backend)
    return backend.prompts[0]


def test_failed_review_prompt_carries_the_jail(tmp_path):
    prompt = _review(_jail(tmp_path), ok=False)
    assert "The builder rewrites ONLY: pkg/mod.py." in prompt


def test_passing_review_prompt_is_unchanged(tmp_path):
    assert "WHAT THE BUILDER CAN CHANGE" not in _review(_jail(tmp_path), ok=True)
