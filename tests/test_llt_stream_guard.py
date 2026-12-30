"""Spec tests for llt.stream_guard.

Contract: kanban/plans/llt-100x-builder/contracts.md, section stream_guard.
The module is imported inside each test so collection succeeds before it exists.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

STOPS = ["=== END ===", "</arg_value>", "</tool_call>", "<|eot_id|>", "<|end_of_text|>"]
BLOCK80 = "".join(chr(97 + i % 26) for i in range(80))


# ---- Executable rules (one test per bullet) ----

def test_exec_single_expect_prefill_normalizes_backslash():
    from llt.stream_guard import build_prefill_and_stops
    assert build_prefill_and_stops(["pkg\\mod.py"]) == {
        "prefill": "=== FILE: pkg/mod.py ===\n",
        "stops": STOPS,
    }


def test_exec_two_expect_no_prefill():
    from llt.stream_guard import build_prefill_and_stops
    assert build_prefill_and_stops(["pkg/a.py", "pkg/b.py"]) == {"prefill": "", "stops": STOPS}


def test_exec_splice_drops_end_stop():
    from llt.stream_guard import build_prefill_and_stops
    assert build_prefill_and_stops(["pkg/mod.py"], is_splice=True) == {
        "prefill": "",
        "stops": ["</arg_value>", "</tool_call>", "<|eot_id|>", "<|end_of_text|>"],
    }


def test_exec_patch_delimiter_prefill_full_stops():
    from llt.stream_guard import build_prefill_and_stops
    assert build_prefill_and_stops(["pkg/mod.py"], is_patch=True) == {
        "prefill": "<<<<<<< SEARCH\n",
        "stops": STOPS[1:],
    }


def test_exec_prose_runaway_249_passes():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("a" * 249, window=500, require_delimiter_within=250) == ""


def test_exec_prose_runaway_250_fails():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("a" * 250, window=500, require_delimiter_within=250) == "prose runaway without delimiter"


def test_exec_prose_runaway_equals_delimiter_passes():
    from llt.stream_guard import detect_stream_runaway
    text = "=== FILE: a.py ===\n" + ("x" * 250)
    assert detect_stream_runaway(text, window=500, require_delimiter_within=250) == ""


def test_exec_prose_runaway_fence_passes():
    from llt.stream_guard import detect_stream_runaway
    text = chr(96) * 3 + "python\n" + ("x" * 250)
    assert detect_stream_runaway(text, window=500, require_delimiter_within=250) == ""


# ---- require_delimiter_within edge cases ----

def test_r2_require_delimiter_default_zero_disabled():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("a" * 1000, window=5000) == ""
    assert detect_stream_runaway("a" * 1000, window=5000, require_delimiter_within=0) == ""


def test_r2_require_delimiter_negative_disabled():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("a" * 1000, window=5000, require_delimiter_within=-5) == ""


def test_r2_require_delimiter_one_char_boundary():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("", window=500, require_delimiter_within=1) == ""
    assert detect_stream_runaway(None, window=500, require_delimiter_within=1) == ""
    assert detect_stream_runaway("a", window=500, require_delimiter_within=1) == "prose runaway without delimiter"


def test_r2_delimiter_only_after_req_still_fails():
    from llt.stream_guard import detect_stream_runaway
    text = ("x" * 250) + "=== FILE: a.py ==="
    assert detect_stream_runaway(text, window=500, require_delimiter_within=250) == "prose runaway without delimiter"


def test_r2_fence_only_after_req_still_fails():
    from llt.stream_guard import detect_stream_runaway
    text = ("x" * 250) + chr(96) * 3
    assert detect_stream_runaway(text, window=500, require_delimiter_within=250) == "prose runaway without delimiter"


def test_r2_delimiter_straddling_req_is_not_inside_prefix():
    from llt.stream_guard import detect_stream_runaway
    text = ("x" * 248) + "===" + ("y" * 10)
    assert detect_stream_runaway(text, window=500, require_delimiter_within=250) == "prose runaway without delimiter"


def test_r2_delimiter_last_char_inside_prefix_passes():
    from llt.stream_guard import detect_stream_runaway
    text = ("x" * 247) + "===" + ("y" * 10)
    assert detect_stream_runaway(text, window=500, require_delimiter_within=250) == ""


def test_r2_prose_guard_precedes_window_gate():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("a" * 250, window=10, min_repeats=1, require_delimiter_within=250) == "prose runaway without delimiter"


def test_r2_prose_guard_precedes_whitespace_runaway():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway(" " * 100, window=20, min_repeats=2, require_delimiter_within=50) == "prose runaway without delimiter"


def test_exec_runaway_clean_code():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("def ok():\n    return 1\n") == ""


def test_exec_runaway_whitespace():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway(" " * 80, window=20, min_repeats=4) == "whitespace runaway"


def test_exec_runaway_repeated_block():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("ab" * 20, window=20, min_repeats=2) == "repeated 20-char block 2x"


def test_exec_runaway_repeated_line():
    from llt.stream_guard import detect_stream_runaway
    text = ("p" * 80) + "\n" + "\n".join([" 0123456789abcdef "] * 4)
    assert detect_stream_runaway(text, window=20, min_repeats=4) == "repeated identical line 4x"


# ---- R1 hidden coverage ----

def test_default_stops_constant():
    from llt.stream_guard import DEFAULT_STOPS
    assert tuple(DEFAULT_STOPS) == tuple(STOPS)


def test_r1_returns_fresh_lists_not_default_stops_object():
    from llt.stream_guard import DEFAULT_STOPS, build_prefill_and_stops
    out = build_prefill_and_stops(["a.py"])
    assert isinstance(out["stops"], list)
    out["stops"].append("x")
    assert build_prefill_and_stops(["a.py"])["stops"] == STOPS
    assert tuple(DEFAULT_STOPS) == tuple(STOPS)


def test_r1_splice_takes_precedence_over_patch():
    from llt.stream_guard import build_prefill_and_stops
    out = build_prefill_and_stops(["a.py"], is_splice=True, is_patch=True)
    assert out == {"prefill": "", "stops": STOPS[1:]}


def test_r1_truthy_non_bool_flags():
    from llt.stream_guard import build_prefill_and_stops
    assert build_prefill_and_stops(["a.py"], is_splice=1)["stops"] == STOPS[1:]
    assert build_prefill_and_stops(["a.py"], is_patch="yes") == {
        "prefill": "<<<<<<< SEARCH\n",
        "stops": STOPS[1:],
    }


def test_r1_blank_entries_ignored_and_stripped():
    from llt.stream_guard import build_prefill_and_stops
    out = build_prefill_and_stops(["", "   ", " pkg\\a.py "])
    assert out == {"prefill": "=== FILE: pkg/a.py ===\n", "stops": STOPS}


def test_r1_empty_expect_no_prefill():
    from llt.stream_guard import build_prefill_and_stops
    assert build_prefill_and_stops([]) == {"prefill": "", "stops": STOPS}
    assert build_prefill_and_stops(["", " "]) == {"prefill": "", "stops": STOPS}


def test_r1_tuple_expect_accepted():
    from llt.stream_guard import build_prefill_and_stops
    assert build_prefill_and_stops(("m.py",))["prefill"] == "=== FILE: m.py ===\n"


# ---- R2 hidden coverage ----

def test_r2_default_kwargs_block_at_320():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway(BLOCK80 * 4) == "repeated 80-char block 4x"


def test_r2_default_threshold_319_vs_320():
    from llt.stream_guard import detect_stream_runaway
    text = BLOCK80 * 4
    assert len(text) == 320
    assert detect_stream_runaway(text[1:]) == ""
    assert detect_stream_runaway(text) == "repeated 80-char block 4x"


def test_r2_default_whitespace_319_vs_320():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway(" " * 319) == ""
    assert detect_stream_runaway(" " * 320) == "whitespace runaway"


def test_r2_whitespace_tail_after_content():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("a" * 300 + " \n\t" * 30) == "whitespace runaway"


def test_r2_window_19_returns_empty():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("ab" * 40, window=19, min_repeats=2) == ""
    assert detect_stream_runaway(" " * 200, window=19, min_repeats=2) == ""


def test_r2_window_20_boundary_active():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("ab" * 20, window=20, min_repeats=2) == "repeated 20-char block 2x"


def test_r2_min_repeats_1_returns_empty():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("ab" * 40, window=20, min_repeats=1) == ""
    assert detect_stream_runaway(" " * 200, window=20, min_repeats=1) == ""


def test_r2_min_repeats_2_active():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway(" " * 40, window=20, min_repeats=2) == "whitespace runaway"


def test_r2_none_and_empty_text():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway(None) == ""
    assert detect_stream_runaway("") == ""


def test_r2_text_shorter_than_window_times_repeats():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("ab" * 19, window=20, min_repeats=2) == ""


def test_r2_line_16_char_stripped_triggers():
    from llt.stream_guard import detect_stream_runaway
    line = " " + "0123456789abcdef" + " "
    text = ("p" * 80) + "\n" + "\n".join([line] * 4)
    assert detect_stream_runaway(text, window=20, min_repeats=4) == "repeated identical line 4x"


def test_r2_line_15_char_stripped_does_not_trigger():
    from llt.stream_guard import detect_stream_runaway
    line = " " + "0123456789abcde" + " "
    text = ("p" * 80) + "\n" + "\n".join([line] * 4)
    assert detect_stream_runaway(text, window=20, min_repeats=4) == ""


def test_r2_line_repeat_default_kwargs():
    from llt.stream_guard import detect_stream_runaway
    text = ("p" * 300) + "\n" + "\n".join(["0123456789abcdef"] * 4)
    assert detect_stream_runaway(text) == "repeated identical line 4x"


def test_r2_line_repeat_default_kwargs_15_char_no_trigger():
    from llt.stream_guard import detect_stream_runaway
    text = ("p" * 300) + "\n" + "\n".join(["0123456789abcde"] * 4)
    assert detect_stream_runaway(text) == ""


def test_r2_line_repeat_needs_last_n_identical():
    from llt.stream_guard import detect_stream_runaway
    same = "0123456789abcdef"
    other = "fedcba9876543210"
    text = ("p" * 80) + "\n" + "\n".join([same, same, same, other])
    assert detect_stream_runaway(text, window=20, min_repeats=4) == ""


def test_r2_line_repeat_counts_only_long_lines():
    from llt.stream_guard import detect_stream_runaway
    same = "0123456789abcdef"
    text = ("p" * 80) + "\n" + "\n".join([same, "short", same, "tiny", same, same])
    assert detect_stream_runaway(text, window=20, min_repeats=4) == "repeated identical line 4x"


def test_r2_line_repeat_fewer_lines_than_min_repeats():
    from llt.stream_guard import detect_stream_runaway
    same = "0123456789abcdef"
    text = ("p" * 80) + "\n" + "\n".join([same, same, same])
    assert detect_stream_runaway(text, window=20, min_repeats=4) == ""


def test_r2_line_repeat_with_min_repeats_2():
    from llt.stream_guard import detect_stream_runaway
    same = "0123456789abcdef"
    text = ("q" * 60) + "\n" + same + "\n" + same
    assert detect_stream_runaway(text, window=20, min_repeats=2) == "repeated identical line 2x"


def test_r2_block_repeat_beats_line_repeat():
    from llt.stream_guard import detect_stream_runaway
    assert detect_stream_runaway("abcdefghijklmnopqrst" * 4, window=20, min_repeats=4) == "repeated 20-char block 4x"


def test_r2_block_not_repeated_returns_empty():
    from llt.stream_guard import detect_stream_runaway
    text = "".join(chr(97 + (i * 7) % 26) + chr(65 + (i * 3) % 26) for i in range(60))
    assert detect_stream_runaway(text, window=20, min_repeats=4) == ""


# ---- patch-loop runaway wiring ----

def _patch_block(search, replace):
    return f"<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


def test_patch_runaway_more_than_20_blocks():
    from llt.stream_guard import detect_stream_runaway
    text = "".join(_patch_block(f"old{i}", f"new{i}") for i in range(21))
    assert detect_stream_runaway(text) == "patch runaway: >20 SEARCH/REPLACE blocks"


def test_patch_runaway_repeated_block():
    from llt.stream_guard import detect_stream_runaway
    text = _patch_block("a = 1", "a = 2") * 2
    assert detect_stream_runaway(text) == "patch runaway: repeated SEARCH/REPLACE block"


def test_patch_runaway_three_consecutive_noops():
    from llt.stream_guard import detect_stream_runaway
    text = "".join(_patch_block(f"same{i}", f"same{i}") for i in range(3))
    assert detect_stream_runaway(text) == "patch runaway: 3 consecutive no-op blocks"


def test_patch_two_block_surgical_passes():
    from llt.stream_guard import detect_stream_runaway
    text = _patch_block("a = 1", "a = 2") + _patch_block("b = 1", "b = 3")
    assert detect_stream_runaway(text) == ""
