"""Pure research-skip and adaptive retry temperature/seed planner."""

GUARD_MSG = "attempt must be an int >= 1"


def should_skip_research(is_single_chunk: bool, has_read_only_tests: bool, is_splice: bool) -> bool:
    """Return True when a splice or a single-chunk run with read-only tests should skip research."""
    return bool(is_splice) or (bool(is_single_chunk) and bool(has_read_only_tests))


def next_attempt_plan(
    attempt: int,
    best_passed: int,
    best_failed: int,
    base_temp: float = 0.2,
    is_patch: bool = False,
    last_compiled: bool = False,
) -> dict:
    """Return the next attempt plan: temperature, mode, and whether to restore the best result."""
    if type(attempt) is not int or attempt < 1:
        raise ValueError(GUARD_MSG)

    low = round(max(0.0, min(1.0, float(base_temp))), 2)

    if attempt == 1:
        return {"temperature": low, "mode": "initial", "restore_best": False}

    if int(best_passed) <= 0:
        if bool(is_patch):
            return {
                "temperature": 0.35 if attempt == 2 else 0.5,
                "mode": "keep_draft" if bool(last_compiled) else "clean_slate",
                "restore_best": False,
            }
        return {
            "temperature": 0.5 if attempt == 2 else 0.7,
            "mode": "keep_draft",
            "restore_best": False,
        }

    if int(best_failed) == 1:
        return {
            "temperature": 0.35 if attempt == 2 else 0.5,
            "mode": "surgical_best",
            "restore_best": True,
        }

    return {
        "temperature": 0.45 if attempt == 2 else 0.65,
        "mode": "refine_best",
        "restore_best": True,
    }
