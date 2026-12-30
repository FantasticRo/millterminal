"""Spec tests for llt.patch_guards (contracts.md, section patch_guards)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

NOOP = "<<<<<<< SEARCH\na=1\n=======\na=1\n>>>>>>> REPLACE\n"


def blk(search, replace):
    return f"<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


# ---- R1 ----

def test_none_text_returns_empty():
    from llt.patch_guards import detect_patch_stream_runaway
    assert detect_patch_stream_runaway(None) == ""


def test_empty_text_returns_empty():
    from llt.patch_guards import detect_patch_stream_runaway
    assert detect_patch_stream_runaway("") == ""


@pytest.mark.parametrize("bad", [0, -1, True, False, "2", None, 2.0])
def test_invalid_max_blocks_returns_empty(bad):
    from llt.patch_guards import detect_patch_stream_runaway
    assert detect_patch_stream_runaway(NOOP, max_blocks=bad) == ""


@pytest.mark.parametrize("bad", [0, -1, True, False, "3", None, 3.0])
def test_invalid_max_consecutive_noops_returns_empty(bad):
    from llt.patch_guards import detect_patch_stream_runaway
    assert detect_patch_stream_runaway(NOOP, max_consecutive_noops=bad) == ""


def test_invalid_limits_return_empty_even_for_runaway_text():
    from llt.patch_guards import detect_patch_stream_runaway
    text = NOOP * 30
    assert detect_patch_stream_runaway(text, max_blocks=0) == ""
    assert detect_patch_stream_runaway(text, max_consecutive_noops=0) == ""


def test_max_blocks_one_single_block_ok():
    from llt.patch_guards import detect_patch_stream_runaway
    text = blk("a = 1", "a = 2")
    assert detect_patch_stream_runaway(text, max_blocks=1, max_consecutive_noops=1) == ""


def test_max_blocks_one_two_blocks_trips():
    from llt.patch_guards import detect_patch_stream_runaway
    text = blk("a = 1", "a = 2") + blk("b = 1", "b = 2")
    assert (detect_patch_stream_runaway(text, max_blocks=1, max_consecutive_noops=1)
            == "patch runaway: >1 SEARCH/REPLACE blocks")


def test_default_max_blocks_20_boundary():
    from llt.patch_guards import detect_patch_stream_runaway
    ok = "".join(blk(f"a{i} = 1", f"a{i} = 2") for i in range(20))
    assert detect_patch_stream_runaway(ok) == ""
    over = ok + blk("a20 = 1", "a20 = 2")
    assert detect_patch_stream_runaway(over) == "patch runaway: >20 SEARCH/REPLACE blocks"


def test_header_cap_counts_incomplete_headers():
    from llt.patch_guards import detect_patch_stream_runaway
    text = "<<<<<<< SEARCH\nx\n" * 3
    assert (detect_patch_stream_runaway(text, max_blocks=2)
            == "patch runaway: >2 SEARCH/REPLACE blocks")


def test_header_cap_handles_crlf_and_cr():
    from llt.patch_guards import detect_patch_stream_runaway
    text = "<<<<<<< SEARCH\r\nx\r<<<<<<< SEARCH\r\ny\r\n"
    assert (detect_patch_stream_runaway(text, max_blocks=1)
            == "patch runaway: >1 SEARCH/REPLACE blocks")


def test_header_marker_width_variants():
    from llt.patch_guards import detect_patch_stream_runaway
    text = "<<<<< SEARCH\nx\n<<<<<<<<< SEARCH\ny\n"
    assert (detect_patch_stream_runaway(text, max_blocks=1)
            == "patch runaway: >1 SEARCH/REPLACE blocks")


# ---- R2 ----

def test_single_noop_trips_at_limit_one():
    from llt.patch_guards import detect_patch_stream_runaway
    text = blk("x = 1", "x = 1")
    assert (detect_patch_stream_runaway(text, max_blocks=5, max_consecutive_noops=1)
            == "patch runaway: 1 consecutive no-op blocks")


def test_repeated_block_detected():
    from llt.patch_guards import detect_patch_stream_runaway
    text = blk("x = 1", "x = 2") + blk("y = 1", "y = 2") + blk("x = 1", "x = 2")
    assert detect_patch_stream_runaway(text) == "patch runaway: repeated SEARCH/REPLACE block"


def test_repeated_block_across_crlf_whitespace_and_equals_replace():
    from llt.patch_guards import detect_patch_stream_runaway
    text = ("<<<<<<< SEARCH\r\n  x = 1  \r\n=======\r\n  x = 2  \r\n>>>>>>> REPLACE\r\n"
            "<<<<<<< SEARCH\nx = 1\n=======REPLACE\nx = 2\n>>>>>>> REPLACE\n")
    assert detect_patch_stream_runaway(text) == "patch runaway: repeated SEARCH/REPLACE block"


def test_noop_reset_after_real_edit_at_limit_two():
    from llt.patch_guards import detect_patch_stream_runaway
    text = blk("a = 1", "a = 1") + blk("b = 1", "b = 2") + blk("c = 1", "c = 1")
    assert detect_patch_stream_runaway(text, max_blocks=5, max_consecutive_noops=2) == ""


def test_default_three_consecutive_noops_trips():
    from llt.patch_guards import detect_patch_stream_runaway
    text = blk("a = 1", "a = 1") + blk("b = 2", "b = 2") + blk("c = 3", "c = 3")
    assert detect_patch_stream_runaway(text) == "patch runaway: 3 consecutive no-op blocks"


def test_default_two_consecutive_noops_ok():
    from llt.patch_guards import detect_patch_stream_runaway
    text = blk("a = 1", "a = 1") + blk("b = 2", "b = 2")
    assert detect_patch_stream_runaway(text) == ""


def test_default_noop_reset_after_real_edit():
    from llt.patch_guards import detect_patch_stream_runaway
    text = (blk("a = 1", "a = 1") + blk("b = 2", "b = 2") + blk("d = 1", "d = 2")
            + blk("c = 3", "c = 3") + blk("e = 4", "e = 4"))
    assert detect_patch_stream_runaway(text) == ""


def test_multiline_blocks_clean_text_ok():
    from llt.patch_guards import detect_patch_stream_runaway
    text = blk("def f():\n    return 1", "def f():\n    return 2")
    assert detect_patch_stream_runaway(text) == ""


def test_plain_text_without_blocks_ok():
    from llt.patch_guards import detect_patch_stream_runaway
    assert detect_patch_stream_runaway("just some prose\nno markers\n") == ""


# ---- R3 ----

def test_dup_none_and_empty():
    from llt.patch_guards import find_duplicate_python_toplevel_defs
    assert find_duplicate_python_toplevel_defs(None) == []
    assert find_duplicate_python_toplevel_defs("") == []


def test_dup_syntax_error_returns_empty():
    from llt.patch_guards import find_duplicate_python_toplevel_defs
    assert find_duplicate_python_toplevel_defs("def broken(:\n") == []


def test_dup_ignores_nested_and_reassignments():
    from llt.patch_guards import find_duplicate_python_toplevel_defs
    src = ("X = 1\nX = 2\ndef f():\n    def inner():\n        return 1\n    return inner()\n"
           "class A:\n    def f(self):\n        return 2\n"
           "class B:\n    def f(self):\n        return 3\n")
    assert find_duplicate_python_toplevel_defs(src) == []


def test_dup_sorted_def_async_class():
    from llt.patch_guards import find_duplicate_python_toplevel_defs
    src = ("class Box:\n    pass\nasync def run():\n    return 1\n"
           "def alpha():\n    return 1\ndef alpha():\n    return 2\n"
           "async def run():\n    return 2\nclass Box:\n    pass\n")
    assert find_duplicate_python_toplevel_defs(src) == ["Box", "alpha", "run"]


def test_dup_def_and_class_same_name():
    from llt.patch_guards import find_duplicate_python_toplevel_defs
    assert find_duplicate_python_toplevel_defs("def dup():\n    return 1\nclass dup:\n    pass\n") == ["dup"]


def test_dup_unique_names_empty():
    from llt.patch_guards import find_duplicate_python_toplevel_defs
    assert find_duplicate_python_toplevel_defs("def a():\n    pass\ndef b():\n    pass\n") == []
