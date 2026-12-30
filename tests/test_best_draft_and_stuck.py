"""Pins for project-d/t09 (2026-11-21): keep the best draft, stop a stuck
chunk, and show the model the contract rule its failing test checks.

t09 reached 19 of 20 tests in each of three local attempts. Attempt 1 held that
draft for five builds, then its last build did not compile, the chunk blocked,
and the revert threw the 19/20 draft away; attempt 2 started from scratch at 15.
Across the three attempts 15 of 19 builds re-failed the SAME test, whose rule (R3:
hash `row["output"]`) the reviews never quoted.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import engine as engine_mod  # noqa: E402
from llt import progress, stages  # noqa: E402
from llt.config import Roster  # noqa: E402
from llt.modelctl import ModelControl  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt.state import Store  # noqa: E402

T09_TAIL = (
    "FAILED kanban/test_holdout_hash.py::test_score_executable_rule"
    "[checked-ignored-and-failed]\n"
    "1 failed, 19 passed in 0.22s\n"
    "FAILED validation.\n"
)

CONTRACT = """## holdout_hash

- R1: `canonical(value)` is `json.dumps(value, sort_keys=True)`.
- R2: `digest(key, value)` is the lowercase hex HMAC-SHA256 of `canonical(value)`.
- R3: `score(rows, key)`: State `"active"` is counted in `checked`, and fails when `digest(key, row["output"]) != row["digest"]`.
- R4: `score` returns `{"checked": int, "ignored": int, "failed": {rule: count}}`.
- R5: `message(failed)` is `""` for an empty dict.

### Executable rules: holdout_hash

- `score([], K) == {"checked": 0, "ignored": 0, "failed": {}}`
"""


# ---------------------------------------------------------------------------
# progress: pure parsing
# ---------------------------------------------------------------------------

def test_parse_pytest_reads_t09s_real_tail():
    s = progress.parse_pytest(T09_TAIL)
    assert (s.passed, s.failed) == (19, 1)
    assert s.failing == ("kanban/test_holdout_hash.py::test_score_executable_rule"
                         "[checked-ignored-and-failed]",)
    assert s.collected


def test_the_loops_own_failed_banner_is_not_a_test_id():
    assert progress.parse_pytest("FAILED validation.\n").failing == ()


def test_a_draft_that_does_not_compile_collected_nothing_and_is_never_better():
    broken = progress.parse_pytest("does not compile:\nx.py: SyntaxError: unmatched ')'")
    assert not broken.collected
    assert not progress.better(broken, None)
    assert not progress.better(broken, progress.parse_pytest(T09_TAIL))


def test_better_needs_strictly_more_passing_tests():
    a = progress.parse_pytest("2 failed, 18 passed in 0.1s")
    b = progress.parse_pytest(T09_TAIL)
    assert progress.better(b, a)
    assert not progress.better(a, b)
    assert not progress.better(b, b), "a tie keeps the earlier draft"


def test_failing_order_does_not_matter():
    one = "FAILED a.py::test_x\nFAILED a.py::test_y\n1 passed, 2 failed"
    two = "FAILED a.py::test_y\nFAILED a.py::test_x\n1 passed, 2 failed"
    assert progress.parse_pytest(one).failing == progress.parse_pytest(two).failing


def test_rules_for_failure_quotes_r3_and_r4_for_t09_and_nothing_else():
    text = progress.rules_for_failure(T09_TAIL, [("contracts.md", CONTRACT)])
    assert 'row["output"]' in text
    assert "- R3:" in text and "- R4:" in text
    assert "- R1:" not in text and "- R5:" not in text
    assert "Executable rules" not in text, "only rule lines, never the sample rows"


def test_rules_for_failure_is_empty_without_a_match_or_references():
    assert progress.rules_for_failure(T09_TAIL, []) == ""
    assert progress.rules_for_failure("1 failed\nFAILED a.py::test_zzz", [("c", CONTRACT)]) == ""
    assert progress.rules_for_failure("3 passed", [("c", CONTRACT)]) == ""


# ---------------------------------------------------------------------------
# engine: driven with fake stages
# ---------------------------------------------------------------------------

async def _noop():
    return 0.0


def _res(stage, ok, detail="", files=None):
    return stages.StageResult(stage=stage, ok=ok, detail=detail, seconds=0.01,
                              model="fake", files=files or [], payload=detail)


@pytest.fixture
def roster() -> Roster:
    r = Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")
    r.max_build_attempts = 7
    r.review_on_pass = False
    return r


def _engine(tmp_path, monkeypatch, roster):
    monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
    eng = engine_mod.Engine(roster=roster, store=Store(tmp_path / "state.db"),
                            modelctl=ModelControl(roster, lms_bin=""))
    monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _noop())
    monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
    monkeypatch.setattr(stages, "run_research", lambda *a, **k: _res("research", True))
    return eng


def _drive(eng, roster, tmp_path, project=None):
    events = []
    eng.subscribe(events.append)

    async def go():
        run_id = eng.store.create_run("g", "demo", roster.policy)
        eng.status.run_id, eng.status.goal = run_id, "g"
        eng.project = project or Project("demo", root=tmp_path / "workspace")
        eng.log_dir = tmp_path / "logs"
        eng.store.add_chunks(run_id, [
            {"name": "c1", "module": "x1.py", "spec": "s", "acceptance": "a"}])
        eng.status.chunk_total = 1
        await eng.start_loop()
        return run_id

    asyncio.run(go())
    return events


def _scripted(monkeypatch, outcomes, prompts=None, reviews=None):
    """Build n writes `x1.py` version n; validate n returns outcomes[n]."""
    state = {"n": 0}

    def build(spec, goal, chunk, project, research, failure, diagnosis, *a, **k):
        state["n"] += 1
        if prompts is not None:
            prompts.append(failure)
        project.write("x1.py", f"VERSION = {state['n']}\n")
        return _res("build", True, "wrote", files=["x1.py"])

    def validate(*a, **k):
        return _res("validate", False, outcomes[min(state["n"], len(outcomes)) - 1])

    def review(spec, chunk, project, v, *a, **k):
        if reviews is not None:
            reviews.append(v.detail)
        return _res("review", True, "fix it")

    monkeypatch.setattr(stages, "run_build", build)
    monkeypatch.setattr(stages, "run_validate", validate)
    monkeypatch.setattr(stages, "run_review", review)
    monkeypatch.setattr(stages, "is_self_explanatory", lambda d: False)


def _counts(passed, failed, test="test_score_x"):
    return f"FAILED t.py::{test}\n{failed} failed, {passed} passed in 0.1s"


def test_a_blocked_chunk_saves_its_best_draft_not_its_last(tmp_path, monkeypatch, roster):
    """The t09 shape: good draft, then a final build that does not compile."""
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 3
    _scripted(monkeypatch, [
        _counts(15, 5, "test_a"),
        _counts(19, 1, "test_b"),                       # best: VERSION = 2
        "does not compile:\nx1.py: SyntaxError: unmatched ')'",
    ])
    events = _drive(eng, roster, tmp_path)

    blocked = [e for e in events if e["kind"] == "chunk_blocked"][0]
    best = blocked["best_draft"]
    assert (best["passed"], best["total"], best["attempt"]) == (19, 20, 2)
    saved = Path(best["dir"])
    assert (saved / "x1.py").read_text(encoding="utf-8") == "VERSION = 2\n"
    assert json.loads((saved / "best_draft.json").read_text())["failing"] == ["t.py::test_b"]
    # The tree itself is still reverted, as before: later chunks stay runnable.
    assert not (tmp_path / "workspace" / "x1.py").exists()


def test_a_chunk_that_never_ran_a_test_saves_no_draft(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 2
    _scripted(monkeypatch, ["does not compile:\nx1.py: SyntaxError: bad"])
    events = _drive(eng, roster, tmp_path)
    assert [e for e in events if e["kind"] == "chunk_blocked"][0]["best_draft"] is None


def test_the_same_failing_test_three_builds_running_blocks_the_chunk(
        tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.stuck_after_builds = 3
    _scripted(monkeypatch, [_counts(18, 2, "test_a"), _counts(19, 1, "test_b")])
    events = _drive(eng, roster, tmp_path)

    blocked = [e for e in events if e["kind"] == "chunk_blocked"][0]
    assert blocked["attempts"] == 4, "build 2, 3, 4 all failed test_b"
    assert "not converging" in blocked["reason"]
    assert any(e["kind"] == "stuck" for e in events)


def test_a_moving_failure_is_not_stuck(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.stuck_after_builds = 3
    roster.max_build_attempts = 5
    _scripted(monkeypatch, [_counts(15, 1, f"test_{c}") for c in "abcde"])
    events = _drive(eng, roster, tmp_path)
    blocked = [e for e in events if e["kind"] == "chunk_blocked"][0]
    assert blocked["attempts"] == 5
    assert not any(e["kind"] == "stuck" for e in events)


def test_stuck_detection_is_off_by_default(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    assert roster.stuck_after_builds == 0
    roster.max_build_attempts = 5
    _scripted(monkeypatch, [_counts(19, 1, "test_b")])
    events = _drive(eng, roster, tmp_path)
    assert [e for e in events if e["kind"] == "chunk_blocked"][0]["attempts"] == 5


def test_the_rule_reaches_the_reviewer_and_the_next_build(tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    roster.max_build_attempts = 2
    prompts, reviews = [], []
    _scripted(monkeypatch, [T09_TAIL], prompts=prompts, reviews=reviews)
    project = Project("demo", root=tmp_path / "workspace",
                      references=[("contracts.md", CONTRACT)])
    _drive(eng, roster, tmp_path, project=project)

    assert 'row["output"]' in reviews[0]
    assert prompts[1].startswith("THE CONTRACT RULES"), "rules lead, so truncation cannot cut them"
    # The stored error is still the raw pytest text the worker condenses.
    chunk = eng.store.chunks(eng.status.run_id)[0]
    assert chunk.last_error.startswith("FAILED kanban/test_holdout_hash.py")
