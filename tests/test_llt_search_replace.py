from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.search_replace import (
    apply_search_replace,
    apply_search_replace_partial,
    parse_search_replace,
)


def test_parse_standard_and_equals_replace_and_line_numbered_blocks():
    raw = (
        "<<<<<<< SEARCH\n"
        "def f():\n"
        "    return 1\n"
        "=======REPLACE\n"
        "def f():\n"
        "    return 2\n"
        ">>>>>>> REPLACE\n"
        "\n"
        "<<<<<<< SEARCH\n"
        "  10| X = 1\n"
        "  11| Y = 2\n"
        "=======\n"
        "  10| X = 9\n"
        "  11| Y = 2\n"
        ">>>>>>> REPLACE\n"
    )
    blocks = parse_search_replace(raw)
    assert blocks == [
        {"search": "def f():\n    return 1", "replace": "def f():\n    return 2"},
        {"search": "X = 1\nY = 2", "replace": "X = 9\nY = 2"},
    ]


def test_apply_exact_noop_and_fuzzy_indentation_shift():
    src = (
        "class Box:\n"
        "    def compute(self, x: int) -> int:\n"
        "        total = x + 1\n"
        "        return total\n"
    )
    # Model emitted top-level indentation (0 spaces instead of 4 spaces) + 1 noop block
    blocks = [
        {"search": "class Box:", "replace": "class Box:"},
        {
            "search": "def compute(self, x: int) -> int:\n    total = x + 1\n    return total",
            "replace": "def compute(self, x: int) -> int:\n    total = x * 2\n    return total",
        },
    ]
    out, applied, skipped = apply_search_replace_partial(src, blocks)
    assert out == (
        "class Box:\n"
        "    def compute(self, x: int) -> int:\n"
        "        total = x * 2\n"
        "        return total\n"
    )
    assert applied == 1
    assert len(skipped) == 1
    assert "SEARCH block #1 is a no-op" in skipped[0]
    # The strict wrapper refuses a batch containing a skipped no-op block.
    with pytest.raises(ValueError, match="SEARCH block #1 is a no-op"):
        apply_search_replace(src, blocks)


def test_all_noop_blocks_raise_in_both_apply_functions():
    src = "a = 1\nb = 2\n"
    blocks = [{"search": "a = 1", "replace": "a = 1"}]
    with pytest.raises(ValueError, match=r"SEARCH block #1 is a no-op"):
        apply_search_replace(src, blocks)
    with pytest.raises(ValueError, match=r"SEARCH block #1 is a no-op"):
        apply_search_replace_partial(src, blocks)


def test_apply_raises_on_missing_or_empty_blocks():
    with pytest.raises(ValueError, match="no SEARCH/REPLACE blocks supplied"):
        apply_search_replace("x = 1\n", [])
    with pytest.raises(ValueError, match="SEARCH block #1 not found"):
        apply_search_replace("x = 1\n", [{"search": "y = 99", "replace": "y = 100"}])


def test_apply_partial_keeps_valid_blocks_and_reports_skipped():
    src = "a = 1\nb = 2\nc = 3\n"
    blocks = [
        {"search": "a = 1", "replace": "a = 10"},
        {"search": "missing_line = 99", "replace": "missing_line = 100"},
        {"search": "c = 3", "replace": "c = 30"},
    ]
    out, applied, skipped = apply_search_replace_partial(src, blocks)
    assert out == "a = 10\nb = 2\nc = 30\n"
    assert applied == 2
    assert len(skipped) == 1
    assert "SEARCH block #2 not found" in skipped[0]
