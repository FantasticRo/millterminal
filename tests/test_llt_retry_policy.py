"""Spec tests for llt.retry_policy.

Contract: kanban/plans/llt-10x-repair/contracts.md, section retry_policy.
The module is imported inside each test so collection succeeds before it
is updated by the implementation card.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

GUARD_MSG = "attempt must be an int >= 1"


# ---- Executable rules (one test per bullet) ----

def test_exec_skip_splice():
    from llt.retry_policy import should_skip_research
    assert should_skip_research(False, False, True) is True


def test_exec_skip_single_chunk_with_tests():
    from llt.retry_policy import should_skip_research
    assert should_skip_research(True, True, False) is True


def test_exec_no_skip_single_chunk_without_tests():
    from llt.retry_policy import should_skip_research
    assert should_skip_research(True, False, False) is False


def test_exec_no_skip_tests_without_single_chunk():
    from llt.retry_policy import should_skip_research
    assert should_skip_research(False, True, False) is False


def test_exec_initial_default_temp():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(1, 0, 0) == {
        "temperature": 0.2, "mode": "initial", "restore_best": False}


def test_exec_initial_rounds_base_temp():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(1, 5, 1, base_temp=0.156) == {
        "temperature": 0.16, "mode": "initial", "restore_best": False}


def test_exec_keep_draft_attempt2():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(2, 0, 4) == {
        "temperature": 0.5, "mode": "keep_draft", "restore_best": False}


def test_exec_keep_draft_attempt3():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(3, 0, 4) == {
        "temperature": 0.7, "mode": "keep_draft", "restore_best": False}


def test_exec_patch_clean_slate_attempt2():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(2, 0, 4, is_patch=True) == {
        "temperature": 0.35, "mode": "clean_slate", "restore_best": False}


def test_exec_patch_clean_slate_attempt3():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(3, 0, 4, is_patch=True) == {
        "temperature": 0.5, "mode": "clean_slate", "restore_best": False}


def test_exec_surgical_best_attempt2():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(2, 19, 1) == {
        "temperature": 0.35, "mode": "surgical_best", "restore_best": True}


def test_exec_surgical_best_attempt3():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(3, 19, 1) == {
        "temperature": 0.5, "mode": "surgical_best", "restore_best": True}


def test_exec_refine_best_attempt2():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(2, 10, 3) == {
        "temperature": 0.45, "mode": "refine_best", "restore_best": True}


def test_exec_refine_best_attempt3():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(3, 10, 3) == {
        "temperature": 0.65, "mode": "refine_best", "restore_best": True}


def test_exec_rejects_zero():
    from llt.retry_policy import next_attempt_plan
    with pytest.raises(ValueError) as ei:
        next_attempt_plan(0, 0, 0)
    assert str(ei.value) == GUARD_MSG


def test_exec_rejects_true():
    from llt.retry_policy import next_attempt_plan
    with pytest.raises(ValueError) as ei:
        next_attempt_plan(True, 0, 0)
    assert str(ei.value) == GUARD_MSG


# ---- R1: should_skip_research ----

def test_r1_all_false_and_all_true():
    from llt.retry_policy import should_skip_research
    assert should_skip_research(False, False, False) is False
    assert should_skip_research(True, True, True) is True


def test_r1_splice_overrides_other_flags():
    from llt.retry_policy import should_skip_research
    assert should_skip_research(True, False, True) is True
    assert should_skip_research(False, True, True) is True


def test_r1_returns_real_bool_for_truthy_inputs():
    from llt.retry_policy import should_skip_research
    assert should_skip_research(0, 0, 1) is True
    assert should_skip_research(1, 1, 0) is True
    assert should_skip_research(1, 0, 0) is False
    assert should_skip_research("", "x", "") is False


# ---- R2: branching, temperature schedule, clamping ----

def test_r2_initial_ignores_best_counts():
    from llt.retry_policy import next_attempt_plan
    for passed, failed in [(0, 0), (7, 1), (3, 9)]:
        assert next_attempt_plan(1, passed, failed) == {
            "temperature": 0.2, "mode": "initial", "restore_best": False}


def test_r2_initial_ignores_is_patch():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(1, 0, 4, is_patch=True) == {
        "temperature": 0.2, "mode": "initial", "restore_best": False}


def test_r2_base_temp_clamps_below_zero():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(1, 0, 0, base_temp=-0.5)["temperature"] == 0.0
    assert next_attempt_plan(1, 0, 0, base_temp=-3)["temperature"] == 0.0


def test_r2_base_temp_clamps_above_one():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(1, 0, 0, base_temp=1.7)["temperature"] == 1.0
    assert next_attempt_plan(1, 0, 0, base_temp=5)["temperature"] == 1.0


def test_r2_base_temp_boundaries_and_rounding():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(1, 0, 0, base_temp=0.0)["temperature"] == 0.0
    assert next_attempt_plan(1, 0, 0, base_temp=1.0)["temperature"] == 1.0
    assert next_attempt_plan(1, 0, 0, base_temp=0.156)["temperature"] == 0.16
    assert next_attempt_plan(1, 0, 0, base_temp=0.3)["temperature"] == 0.3


def test_r2_base_temp_does_not_affect_retries():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(2, 0, 4, base_temp=0.9)["temperature"] == 0.5
    assert next_attempt_plan(2, 0, 4, base_temp=0.9, is_patch=True)["temperature"] == 0.35
    assert next_attempt_plan(2, 19, 1, base_temp=0.9)["temperature"] == 0.35
    assert next_attempt_plan(2, 10, 3, base_temp=0.9)["temperature"] == 0.45


def test_r2_keep_draft_when_nothing_passed_regardless_of_failed():
    from llt.retry_policy import next_attempt_plan
    for failed in (0, 1, 2, 50):
        got = next_attempt_plan(2, 0, failed)
        assert got == {"temperature": 0.5, "mode": "keep_draft", "restore_best": False}


def test_r2_patch_clean_slate_regardless_of_failed():
    from llt.retry_policy import next_attempt_plan
    for failed in (0, 1, 2, 50):
        got = next_attempt_plan(2, 0, failed, is_patch=True)
        assert got == {"temperature": 0.35, "mode": "clean_slate", "restore_best": False}


def test_r2_keep_draft_for_negative_passed():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(2, -1, 1) == {
        "temperature": 0.5, "mode": "keep_draft", "restore_best": False}
    assert next_attempt_plan(2, -1, 1, is_patch=True) == {
        "temperature": 0.35, "mode": "clean_slate", "restore_best": False}


def test_r2_is_patch_irrelevant_once_something_passed():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(2, 19, 1, is_patch=True) == {
        "temperature": 0.35, "mode": "surgical_best", "restore_best": True}
    assert next_attempt_plan(3, 10, 3, is_patch=True) == {
        "temperature": 0.65, "mode": "refine_best", "restore_best": True}


def test_r2_surgical_only_when_exactly_one_failed():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(2, 1, 1)["mode"] == "surgical_best"
    assert next_attempt_plan(2, 1, 2)["mode"] == "refine_best"
    assert next_attempt_plan(2, 1, 0)["mode"] == "refine_best"


def test_r2_later_attempts_use_second_temperature():
    from llt.retry_policy import next_attempt_plan
    for attempt in (3, 4, 9):
        assert next_attempt_plan(attempt, 0, 4) == {
            "temperature": 0.7, "mode": "keep_draft", "restore_best": False}
        assert next_attempt_plan(attempt, 0, 4, is_patch=True) == {
            "temperature": 0.5, "mode": "clean_slate", "restore_best": False}
        assert next_attempt_plan(attempt, 19, 1) == {
            "temperature": 0.5, "mode": "surgical_best", "restore_best": True}
        assert next_attempt_plan(attempt, 10, 3) == {
            "temperature": 0.65, "mode": "refine_best", "restore_best": True}


def test_r2_restore_best_is_real_bool():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(1, 1, 1)["restore_best"] is False
    assert next_attempt_plan(2, 0, 1)["restore_best"] is False
    assert next_attempt_plan(2, 0, 1, is_patch=True)["restore_best"] is False
    assert next_attempt_plan(2, 1, 1)["restore_best"] is True
    assert next_attempt_plan(2, 1, 2)["restore_best"] is True


def test_r2_plan_has_exactly_three_keys():
    from llt.retry_policy import next_attempt_plan
    for args in [(1, 0, 0), (2, 0, 4), (2, 19, 1), (2, 10, 3)]:
        assert set(next_attempt_plan(*args)) == {"temperature", "mode", "restore_best"}


# ---- R3: input guard ----

@pytest.mark.parametrize("bad", [0, -1, True, False, "2", 2.0, None])
def test_r3_rejects_invalid_attempt(bad):
    from llt.retry_policy import next_attempt_plan
    with pytest.raises(ValueError) as ei:
        next_attempt_plan(bad, 0, 0)
    assert str(ei.value) == GUARD_MSG


@pytest.mark.parametrize("bad", [0, -1, True, False, "2", None])
def test_r3_rejects_invalid_attempt_when_patch(bad):
    from llt.retry_policy import next_attempt_plan
    with pytest.raises(ValueError) as ei:
        next_attempt_plan(bad, 0, 0, is_patch=True)
    assert str(ei.value) == GUARD_MSG


def test_r3_accepts_attempt_one_and_up():
    from llt.retry_policy import next_attempt_plan
    assert next_attempt_plan(1, 0, 0)["mode"] == "initial"
    assert next_attempt_plan(2, 0, 0)["mode"] == "keep_draft"
    assert next_attempt_plan(2, 0, 0, is_patch=True)["mode"] == "clean_slate"
