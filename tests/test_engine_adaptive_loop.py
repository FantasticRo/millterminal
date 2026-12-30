"""Engine wiring: research skip, fault-localized review skip, adaptive retry."""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import engine as engine_mod  # noqa: E402
from llt import stages  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from test_best_draft_and_stuck import (  # noqa: E402
    _counts, _drive, _engine, _res, roster,  # noqa: F401
)

ACTIONABLE = (
    "=================== FAILURES ===================\n"
    "___ test_add ___\n"
    "t.py:3: in test_add\n"
    ">   assert add(1, 2) == 3\n"
    "E   assert 0 == 3\n"
    "=== short test summary info ===\n"
    "FAILED t.py::test_add\n1 failed, 0 passed in 0.1s\n"
)


def _temp_roster(roster, temp=0.2):
    build = roster.stage("build")
    patched = dataclasses.replace(build, temperature=temp)
    orig = roster.stage
    roster.stage = lambda name: patched if name == "build" else orig(name)
    return roster


def _script(monkeypatch, outcomes, temps, research_calls=None, reviews=None):
    state = {"n": 0}

    def research(*a, **k):
        if research_calls is not None:
            research_calls.append(1)
        return _res("research", True, "notes")

    def build(spec, goal, chunk, project, *a, **k):
        state["n"] += 1
        temps.append(spec.temperature)
        project.write("x1.py", f"VERSION = {state['n']}\n")
        return _res("build", True, "wrote", files=["x1.py"])

    def validate(*a, **k):
        return _res("validate", False, outcomes[min(state["n"], len(outcomes)) - 1])

    def review(spec, chunk, project, v, *a, **k):
        if reviews is not None:
            reviews.append(v.detail)
        return _res("review", True, "fix it")

    monkeypatch.setattr(stages, "run_research", research)
    monkeypatch.setattr(stages, "run_build", build)
    monkeypatch.setattr(stages, "run_validate", validate)
    monkeypatch.setattr(stages, "run_review", review)
    monkeypatch.setattr(stages, "is_self_explanatory", lambda d: False)


def test_single_chunk_with_read_only_tests_skips_research(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 1
    calls, temps = [], []
    _script(monkeypatch, [_counts(1, 1)], temps, research_calls=calls)
    project = Project("demo", root=tmp_path / "workspace")
    monkeypatch.setattr(project, "read_only_tests", lambda: ["t.py"])
    events = _drive(eng, roster, tmp_path, project=project)
    assert calls == []
    assert any(e["kind"] == "stage_skipped" and e["stage"] == "research" for e in events)


def test_splice_target_skips_research(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 1
    calls, temps = [], []
    _script(monkeypatch, [_counts(1, 1)], temps, research_calls=calls)
    project = Project("demo", root=tmp_path / "workspace",
                      splice_targets={"x1.py": {}})
    events = _drive(eng, roster, tmp_path, project=project)
    assert calls == []
    assert any(e["kind"] == "stage_skipped" and e["stage"] == "research" for e in events)


def test_plain_single_chunk_still_runs_research(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 1
    calls, temps = [], []
    _script(monkeypatch, [_counts(1, 1)], temps, research_calls=calls)
    _drive(eng, roster, tmp_path)
    assert calls == [1]


def test_actionable_fault_focus_skips_review_and_feeds_summary(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 2
    temps, reviews = [], []
    _script(monkeypatch, [ACTIONABLE], temps, reviews=reviews)
    events = _drive(eng, roster, tmp_path)
    # Attempt 1 skips review for fast fault-localized retry; Attempt 2 escalates to review!
    assert len(reviews) == 1
    assert any(e["kind"] == "stage_skipped" and e["stage"] == "review"
               and "fault localization" in e["detail"] for e in events)


def _spy_reads(monkeypatch, seen):
    orig_build = stages.run_build

    def spy(spec, goal, chunk, project, *a, **k):
        if chunk.attempts >= 1:
            seen.append(project.read("x1.py"))
        return orig_build(spec, goal, chunk, project, *a, **k)

    monkeypatch.setattr(stages, "run_build", spy)


def test_zero_pass_whole_file_keeps_draft_temperatures(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    _temp_roster(roster)
    roster.max_build_attempts = 3
    temps, seen = [], []
    _script(monkeypatch, [_counts(0, 3)], temps)
    _spy_reads(monkeypatch, seen)
    _drive(eng, roster, tmp_path)
    assert temps == [0.2, 0.5, 0.7]
    # The previous attempt's draft stays on disk for the retry.
    assert seen == ["VERSION = 1\n", "VERSION = 2\n"]


def test_zero_pass_auto_patch_goes_clean_slate_and_reverts(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    _temp_roster(roster)
    roster.max_build_attempts = 3
    temps, seen = [], []
    _script(monkeypatch, [_counts(0, 3)], temps)
    _spy_reads(monkeypatch, seen)
    ws = tmp_path / "workspace"
    ws.mkdir()
    base = "BASE = 1\n" * 5
    (ws / "x1.py").write_text(base, encoding="utf-8")
    project = Project("demo", root=ws, direct=True, allow_globs=["x1.py"], auto_patch_min_bytes=10)
    assert project.is_auto_patch_target("x1.py")
    _drive(eng, roster, tmp_path, project=project)
    assert temps == [0.2, 0.35, 0.5]
    assert seen == [base, base]


def test_best_draft_is_restored_with_surgical_temperature(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    _temp_roster(roster)
    roster.max_build_attempts = 2
    temps, seen = [], []
    _script(monkeypatch, [_counts(5, 1)], temps)
    _spy_reads(monkeypatch, seen)
    _drive(eng, roster, tmp_path)
    assert temps == [0.2, 0.35]
    assert seen == ["VERSION = 1\n"]


def test_inrepo_jail_treats_infeasible_review_as_advice_not_abort(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 2
    state = {"n": 0}

    def build(spec, goal, chunk, project, *a, **k):
        state["n"] += 1
        project.write("x1.py", f"VERSION = {state['n']}\n")
        return _res("build", True, "wrote", files=["x1.py"])

    def validate(*a, **k):
        if state["n"] == 1:
            return _res("validate", False, _counts(0, 1))
        return _res("validate", True, "1 test(s) passed")

    monkeypatch.setattr(stages, "run_research", lambda *a, **k: _res("research", True, ""))
    monkeypatch.setattr(stages, "run_build", build)
    monkeypatch.setattr(stages, "run_validate", validate)
    monkeypatch.setattr(stages, "run_review", lambda *a, **k: _res("review", True, "INFEASIBLE: module incomplete"))
    monkeypatch.setattr(stages, "is_self_explanatory", lambda d: False)

    ws = tmp_path / "workspace"
    ws.mkdir()
    project = Project("demo", root=ws, direct=True, allow_globs=["x1.py"])
    events = _drive(eng, roster, tmp_path, project=project)
    assert any(e["kind"] == "chunk_sealed" for e in events)


def test_stuck_after_builds_recognizes_advancing_assertion_lines(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 4
    roster.stuck_after_builds = 3
    state = {"n": 0}

    def build(spec, goal, chunk, project, *a, **k):
        state["n"] += 1
        project.write("x1.py", f"VERSION = {state['n']}\n")
        return _res("build", True, "wrote", files=["x1.py"])

    def validate(*a, **k):
        ln = 10 + state["n"]
        if state["n"] < 4:
            det = (
                "=================== FAILURES ===================\n"
                "___ test_big_flow ___\n"
                f"t.py:{ln}: in test_big_flow\n"
                f">   assert step_{state['n']} == True\n"
                "E   assert False == True\n"
                "=== short test summary info ===\n"
                "FAILED t.py::test_big_flow\n1 failed, 3 passed in 0.1s\n"
            )
            return _res("validate", False, det)
        return _res("validate", True, "4 test(s) passed")

    monkeypatch.setattr(stages, "run_research", lambda *a, **k: _res("research", True, ""))
    monkeypatch.setattr(stages, "run_build", build)
    monkeypatch.setattr(stages, "run_validate", validate)
    monkeypatch.setattr(stages, "run_review", lambda *a, **k: _res("review", True, "advance"))
    monkeypatch.setattr(stages, "is_self_explanatory", lambda d: False)

    events = _drive(eng, roster, tmp_path)
    assert state["n"] == 4
    assert any(e["kind"] == "chunk_sealed" for e in events)


def test_zero_pass_auto_patch_keeps_compile_clean_draft_across_integration_steps(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    _temp_roster(roster)
    roster.max_build_attempts = 3
    temps, seen = [], []
    # A real pytest run that compiled and ran tests (0 passed, 2 failed) triggers keep_draft on Attempt 2!
    _script(monkeypatch, ["pytest exited 1:\nFF\n2 failed in 0.1s"], temps)
    _spy_reads(monkeypatch, seen)
    ws = tmp_path / "workspace"
    ws.mkdir()
    base = "BASE = 1\n" * 5
    (ws / "x1.py").write_text(base, encoding="utf-8")
    project = Project("demo", root=ws, direct=True, allow_globs=["x1.py"], auto_patch_min_bytes=10)
    _drive(eng, roster, tmp_path, project=project)
    assert temps == [0.2, 0.35, 0.5]
    # Attempt 1 wrote VERSION = 1 and compiled+ran pytest -> Attempt 2 sees VERSION = 1, not reverted base!
    assert seen == ["VERSION = 1\n", "VERSION = 2\n"]
