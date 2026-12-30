"""Tests for retired-hypothesis review diagnosis, retry micro-cards, and amnesia prevention."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from llt import prompts, stages  # noqa: E402
from llt.config import Contract, StageSpec  # noqa: E402
from llt.lang import PYTHON_PROFILE  # noqa: E402
from llt.retry_cards import (  # noqa: E402
    extract_primary_hypothesis,
    format_retired_hypotheses,
    select_retry_micro_card,
)
from llt.sandbox import Project  # noqa: E402
from llt.search_replace import parse_search_replace  # noqa: E402
from test_best_draft_and_stuck import _engine, _res, roster  # noqa: E402,F401


# ---------------------------------------------------------------------------
# 1. Retired-hypothesis extraction & formatting
# ---------------------------------------------------------------------------

def test_extract_primary_hypothesis_prefers_chosen_or_root_cause_line():
    rev = (
        "1. H1: regex misses whitespace; H2: slice index off by one.\n"
        "2. Chosen hypothesis: `_is_grep_only_block` treats `StringAssert.Contains` as behavioral.\n"
        "3. Specific fix: exclude `StringAssert` from production calls."
    )
    assert extract_primary_hypothesis(rev) == (
        "`_is_grep_only_block` treats `StringAssert.Contains` as behavioral."
    )


def test_format_retired_hypotheses_dedupes_and_marks_retired():
    hist = [
        "Chosen hypothesis: regex treats StringAssert as behavioral\nSpecific fix: update regex",
        "Root cause: regex treats StringAssert as behavioral\nFix: same",
        "Chosen hypothesis: `_block_body` returns empty leading slice",
    ]
    rev_block = format_retired_hypotheses(hist, for_reviewer=True)
    assert "RETIRED HYPOTHESES" in rev_block
    assert rev_block.count("[RETIRED]") == 2
    assert "StringAssert" in rev_block
    assert "_block_body" in rev_block

    bld_block = format_retired_hypotheses(hist, for_reviewer=False)
    assert "ALREADY TRIED AND RETIRED" in bld_block
    assert bld_block.count("[RETIRED]") == 2


def test_run_review_injects_retired_hypotheses_only_on_failure(tmp_path):
    project = Project("demo", root=tmp_path, direct=True, allow_globs=("pkg/mod.py",))
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    chunk = SimpleNamespace(name="c", spec="s", acceptance="a", module="pkg/mod.py")
    spec = StageSpec("review", "fake", "chunkdiag")

    seen: list[str] = []

    class FakeBackend:
        def call(self, s, prompt, **kw):
            seen.append(prompt)
            return stages.LLMResult(text="Chosen hypothesis: new cause", role="chunkdiag", model="m", seconds=0.01)

    # Attempt 1 failure with empty history -> no RETIRED HYPOTHESES block
    v_fail = stages.StageResult("validate", False, "assert 1 == 2")
    stages.run_review(spec, chunk, project, v_fail, backend=FakeBackend(), history=[])
    assert "RETIRED HYPOTHESES (" not in seen[-1]
    assert "Chosen hypothesis:" in seen[-1]

    # Attempt 2 failure with prior diagnosis -> RETIRED HYPOTHESES injected into reviewer prompt
    stages.run_review(
        spec, chunk, project, v_fail, backend=FakeBackend(),
        history=["Chosen hypothesis: wrong trim logic\nSpecific fix: strip spaces"],
    )
    assert "RETIRED HYPOTHESES" in seen[-1]
    assert "[RETIRED] wrong trim logic" in seen[-1]

    # Passing audit -> never injects retired hypotheses
    v_pass = stages.StageResult("validate", True, "1 passed")
    stages.run_review(
        spec, chunk, project, v_pass, backend=FakeBackend(),
        history=["Chosen hypothesis: wrong trim logic"],
    )
    assert "RETIRED HYPOTHESES" not in seen[-1]


# ---------------------------------------------------------------------------
# 2. Error-triggered retry micro-cards & static prefix preservation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "failure,mode,expected_phrase",
    [
        ("", "patch", ""),
        ("pytest exited 1:\nFAILED test_foo.py::test_bar", "patch", ""),
        ("model produced no === FILE: === sections\n\n<tool_call>bash<arg_key>command", "whole", "NO TOOL CALLS"),
        ("patch could not be applied: unknown patch target: <qualname>", "patch", "PATCH FORMAT"),
        ("patch could not be applied: SEARCH block #1 is a no-op (identical search and replace)", "patch", "NO-OP PATCH"),
        ("patch could not be applied: SEARCH block #2 not found in source: 'return x'", "patch", "SEARCH MISMATCH"),
        ("patched pkg/mod.py has duplicate top-level definitions: brace_symbol_spans", "patch", "DUPLICATE DEF"),
        ("model produced no === FILE: === sections\n\n====>>>>>>> REPLACE", "patch", "MALFORMED PATCH DELIMITER"),
        ("refused write: new_src is syntactically invalid", "splice", "SPLICE FORMAT"),
        ("a secret is being returned to the caller: mod.cs:12 returns a value built from a secret parameter", "whole", "SECRET TAINT GATE"),
        ("Program.cs(9,17): error CS0117: 'Path' does not contain a definition for 'GetRelativePath'", "whole", ".NET FRAMEWORK"),
    ],
)
def test_select_retry_micro_card_triggers_only_on_matching_trap(failure, mode, expected_phrase):
    card = select_retry_micro_card(failure, mode=mode, module="pkg/mod.py")
    if not expected_phrase:
        assert card == ""
    else:
        assert expected_phrase in card
        assert len(card) < 360  # compact micro-card budget


def test_micro_card_keeps_attempt1_clean_and_preserves_static_kv_prefix(tmp_path, monkeypatch):
    src = "def alpha(x):\n    return x + 1\n" * 60
    (tmp_path / "mod.py").write_text(src, encoding="utf-8")
    project = Project(
        "demo", root=tmp_path, direct=True, allow_globs=("mod.py",),
        auto_patch_min_bytes=100, profile=PYTHON_PROFILE,
    )
    spans = stages._symbol_spans_for_profile(src, "python")
    chunk = SimpleNamespace(idx=1, name="c", spec="fix alpha", acceptance="passes", module="mod.py")
    spec = StageSpec("build", "m", "codegen")

    prompts_seen: list[str] = []

    def fake_call(s, prompt, **kw):
        prompts_seen.append(prompt)
        return stages.LLMResult(
            text="<<<<<<< SEARCH\n    return x + 1\n=======\n    return x + 2\n>>>>>>> REPLACE\n",
            role="codegen", model="m", seconds=0.01,
        )

    monkeypatch.setattr(stages, "call", fake_call)

    # Attempt 1: zero retry feedback or micro-card
    stages._run_build_auto_patch(spec, "goal", chunk, project, "mod.py", spans)
    # Attempt 2: no-op failure triggers micro-card + retired hypothesis in tail ONLY
    stages._run_build_auto_patch(
        spec, "goal", chunk, project, "mod.py", spans,
        failure="patch could not be applied: SEARCH block #1 is a no-op (identical search and replace)",
        review="Chosen hypothesis: current fix",
        history=["Chosen hypothesis: old retired fix", "Chosen hypothesis: current fix"],
    )

    p1, p2 = prompts_seen
    assert "RETRY TRAP FIX" not in p1
    assert "RETRY TRAP FIX (NO-OP PATCH)" in p2
    assert "[RETIRED] old retired fix" in p2
    # Current review is in DIAGNOSIS, not duplicated as retired!
    assert "[RETIRED] current fix" not in p2

    # Static prefix through `context` + `facts` + `goal` + `research` is 100% byte-identical!
    anchor = "IMPLEMENTATION NOTES\n(none)\n"
    idx = p1.index(anchor) + len(anchor)
    assert p1[:idx] == p2[:idx]


# ---------------------------------------------------------------------------
# 3. Garbled closing marker recovery (`====>>>>>>> REPLACE`)
# ---------------------------------------------------------------------------

def test_parse_search_replace_recovers_garbled_equals_replace_closer():
    raw = (
        "<<<<<<< SEARCH\n"
        "def f():\n"
        "    return False\n"
        "=======\n"
        "def f():\n"
        "    return True\n"
        "====>>>>>>> REPLACE\n"
    )
    blocks = parse_search_replace(raw)
    assert len(blocks) == 1
    assert "return True" in blocks[0]["replace"]


# ---------------------------------------------------------------------------
# 4. Engine: build-failure amnesia prevention + reviewer history threading
# ---------------------------------------------------------------------------

def test_engine_preserves_validation_failure_across_failed_patch_and_threads_review_history(
    tmp_path, monkeypatch, roster
):
    """Regression for project-e/t02: a failed/no-op patch on attempt 2 must
    NOT wipe out attempt 1's failing test assertions when calling attempt 3's build,
    and attempt 2+ reviews must receive prior diagnoses to retire."""
    roster.max_build_attempts = 4
    eng = _engine(tmp_path, monkeypatch, roster)

    build_failures_seen: list[str] = []
    build_diagnoses_seen: list[str] = []
    review_histories_seen: list[list[str]] = []
    state = {"b": 0, "v": 0}

    def fake_build(spec, goal, chunk, project, research="", failure="", review="",
                   log_dir=None, contract=None, history=None, **kw):
        state["b"] += 1
        build_failures_seen.append(failure)
        build_diagnoses_seen.append(review)
        if state["b"] == 1:
            project.write("x1.py", "def f():\n    return 1\n")
            return _res("build", True, "wrote x1.py", files=["x1.py"])
        if state["b"] == 2:
            # Simulate a failed surgical patch (e.g. SEARCH block not found or no-op)
            return _res(
                "build", False,
                "patch could not be applied: SEARCH block #1 is a no-op (identical search and replace)",
            )
        if state["b"] == 3:
            project.write("x1.py", "def f():\n    return 2\n")
            return _res("build", True, "wrote x1.py", files=["x1.py"])
        project.write("x1.py", "def f():\n    return 42\n")
        return _res("build", True, "wrote x1.py", files=["x1.py"])

    def fake_validate(*a, **k):
        state["v"] += 1
        if state["v"] == 1:
            return _res("validate", False, "FAILED test_x1.py::test_answer\nE   assert 1 == 42\n1 failed, 3 passed in 0.1s")
        if state["v"] == 2:
            return _res("validate", False, "FAILED test_x1.py::test_answer\nE   assert 2 == 42\n1 failed, 3 passed in 0.1s")
        return _res("validate", True, "4 passed in 0.1s")

    def fake_review(spec, chunk, project, v, log_dir=None, contract=None, history=None, **kw):
        review_histories_seen.append(list(history or []))
        idx = len(review_histories_seen)
        return _res("review", True, f"Chosen hypothesis: cause #{idx}")

    monkeypatch.setattr(stages, "run_research", lambda *a, **k: _res("research", True, "notes"))
    monkeypatch.setattr(stages, "run_build", fake_build)
    monkeypatch.setattr(stages, "run_validate", fake_validate)
    monkeypatch.setattr(stages, "run_review", fake_review)
    monkeypatch.setattr(stages, "is_self_explanatory", lambda d: False)

    async def go():
        rid = eng.store.create_run("g", "demo", roster.policy)
        eng.status.run_id, eng.status.goal = rid, "g"
        eng.project = Project("demo", root=tmp_path / "ws")
        eng.log_dir = tmp_path / "logs"
        eng.store.add_chunks(rid, [{"name": "c1", "module": "x1.py", "spec": "s", "acceptance": "a"}])
        eng.status.chunk_total = 1
        await eng.start_loop()
        return rid

    rid = asyncio.run(go())
    assert eng.store.chunks(rid)[0].status == "sealed"

    # Build 3 (right after Build 2's no-op patch error) MUST see BOTH the patch error
    # AND the unresolved test failure + diagnosis from Validate 1 / Review 1!
    assert "no-op" in build_failures_seen[2]
    assert "ACTIVE VALIDATION FAILURE STILL UNRESOLVED" in build_failures_seen[2]
    assert "assert 1 == 42" in build_failures_seen[2]
    assert build_diagnoses_seen[2] == "Chosen hypothesis: cause #1"

    # Review 1 saw empty history; Review 2 saw Review 1's hypothesis to retire!
    assert review_histories_seen == [[], ["Chosen hypothesis: cause #1"]]
