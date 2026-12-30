"""Spec tests for llt.patch_focus.

Contract: kanban/plans/llt-10x-repair/contracts.md, section patch_focus.
The module is imported inside each test so collection succeeds before it exists.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _src(n):
    return "\n".join(f"l{i}" for i in range(1, n + 1))


def _num(i, n=None):
    return f"{i:4d}| l{i}"


def _omit(k):
    return f"  ... [{k} lines omitted] ..."


def _focused(index_lines, body_lines):
    return "SYMBOL INDEX:\n" + "\n".join(index_lines) + "\n\nFOCUSED SOURCE:\n" + "\n".join(body_lines)


# ---- select_patch_focus_symbols: executable rules ----

def test_exec_select_empty_spans():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols({}, "foo") == []


def test_exec_select_max_symbols_zero():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols({"foo": [1, 2]}, "foo", max_symbols=0) == []


def test_exec_select_leaf_match_with_neighbor():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"a": [1, 3], "Cls.b": [5, 8], "Cls.c": [10, 12], "d": [14, 16]}
    got = select_patch_focus_symbols(spans, "fix b bug", neighbor_radius=1, max_symbols=8)
    assert got == ["a", "Cls.b", "Cls.c"]


def test_exec_select_direct_before_neighbors_under_cap():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"a": [1, 3], "b": [5, 7], "c": [9, 11], "d": [13, 15]}
    assert select_patch_focus_symbols(spans, "a and d", neighbor_radius=1, max_symbols=2) == ["a", "d"]


# ---- select_patch_focus_symbols: R1 ----

def test_select_negative_max_symbols():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols({"foo": [1, 2]}, "foo", max_symbols=-3) == []


def test_select_no_match_returns_empty():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols({"foo": [1, 2], "bar": [4, 5]}, "nothing here") == []


def test_select_empty_and_none_query():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols({"foo": [1, 2]}, "") == []
    assert select_patch_focus_symbols({"foo": [1, 2]}, None) == []


def test_select_plain_name_match_single():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"foo": [1, 2], "bar": [4, 5], "baz": [7, 8]}
    assert select_patch_focus_symbols(spans, "foo", neighbor_radius=0) == ["foo"]


def test_select_tokens_split_on_punctuation():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"foo": [1, 2], "bar": [4, 5], "baz": [7, 8]}
    got = select_patch_focus_symbols(spans, "call(bar)->x", neighbor_radius=0)
    assert got == ["bar"]


def test_select_leaf_matches_on_last_dot_only():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"a.b.c": [1, 2], "z": [4, 5]}
    assert select_patch_focus_symbols(spans, "c", neighbor_radius=0) == ["a.b.c"]
    assert select_patch_focus_symbols(spans, "b", neighbor_radius=0) == []
    assert select_patch_focus_symbols(spans, "a", neighbor_radius=0) == []


def test_select_qualifier_alone_does_not_match():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols({"Cls.b": [1, 2]}, "Cls") == []


def test_select_underscore_and_digit_identifiers():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"_priv2": [1, 2], "other": [4, 5]}
    assert select_patch_focus_symbols(spans, "x _priv2 y", neighbor_radius=0) == ["_priv2"]


def test_select_output_in_document_order_not_query_order():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"a": [1, 2], "b": [4, 5], "c": [7, 8], "d": [10, 11]}
    assert select_patch_focus_symbols(spans, "c a", neighbor_radius=0) == ["a", "c"]


def test_select_tie_break_by_name():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"b": [1, 2], "a": [1, 2]}
    assert select_patch_focus_symbols(spans, "a b", neighbor_radius=0) == ["a", "b"]


def test_select_start_compared_numerically():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"x": [10, 12], "y": [2, 3]}
    assert select_patch_focus_symbols(spans, "x y", neighbor_radius=0) == ["y", "x"]


def test_select_end_breaks_start_tie():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"p": [1, 5], "q": [1, 3]}
    assert select_patch_focus_symbols(spans, "p q", neighbor_radius=0) == ["q", "p"]


def test_select_neighbors_use_sorted_order_not_dict_order():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {"c": [9, 10], "a": [1, 2], "b": [5, 6]}
    assert select_patch_focus_symbols(spans, "b", neighbor_radius=1) == ["a", "b", "c"]


def _ten():
    return {f"s{i}": [i * 3 + 1, i * 3 + 2] for i in range(10)}


def test_select_default_radius_is_one():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols(_ten(), "s5") == ["s4", "s5", "s6"]


def test_select_radius_zero_only_direct():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols(_ten(), "s5", neighbor_radius=0) == ["s5"]


def test_select_negative_radius_treated_as_zero():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols(_ten(), "s5", neighbor_radius=-2) == ["s5"]


def test_select_radius_two():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols(_ten(), "s5", neighbor_radius=2) == ["s3", "s4", "s5", "s6", "s7"]


def test_select_neighbors_clipped_at_edges():
    from llt.patch_focus import select_patch_focus_symbols
    assert select_patch_focus_symbols(_ten(), "s0", neighbor_radius=1) == ["s0", "s1"]
    assert select_patch_focus_symbols(_ten(), "s9", neighbor_radius=1) == ["s8", "s9"]


def test_select_default_max_symbols_is_eight():
    from llt.patch_focus import select_patch_focus_symbols
    spans = _ten()
    query = " ".join(spans)
    assert select_patch_focus_symbols(spans, query) == [f"s{i}" for i in range(8)]


def test_select_max_symbols_exact_direct_cap_no_neighbors():
    from llt.patch_focus import select_patch_focus_symbols
    spans = _ten()
    got = select_patch_focus_symbols(spans, "s1 s5", neighbor_radius=1, max_symbols=2)
    assert got == ["s1", "s5"]


def test_select_max_symbols_truncates_direct_matches_in_order():
    from llt.patch_focus import select_patch_focus_symbols
    spans = _ten()
    got = select_patch_focus_symbols(spans, "s7 s2 s4", neighbor_radius=1, max_symbols=2)
    assert got == ["s2", "s4"]


def test_select_neighbor_fill_stops_at_cap():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {f"s{i}": [i * 3 + 1, i * 3 + 2] for i in range(5)}
    got4 = select_patch_focus_symbols(spans, "s1 s3", neighbor_radius=1, max_symbols=4)
    assert got4 == ["s0", "s1", "s2", "s3"]
    got3 = select_patch_focus_symbols(spans, "s1 s3", neighbor_radius=1, max_symbols=3)
    assert got3 == ["s0", "s1", "s3"]


def test_select_lower_neighbor_added_before_upper():
    from llt.patch_focus import select_patch_focus_symbols
    got = select_patch_focus_symbols(_ten(), "s5", neighbor_radius=1, max_symbols=2)
    assert got == ["s4", "s5"]


def test_select_distance_one_for_all_matches_before_distance_two():
    from llt.patch_focus import select_patch_focus_symbols
    spans = {f"s{i}": [i * 3 + 1, i * 3 + 2] for i in range(8)}
    got = select_patch_focus_symbols(spans, "s2 s5", neighbor_radius=2, max_symbols=5)
    assert got == ["s1", "s2", "s3", "s4", "s5"]


def test_select_neighbor_already_chosen_not_duplicated():
    from llt.patch_focus import select_patch_focus_symbols
    got = select_patch_focus_symbols(_ten(), "s4 s5", neighbor_radius=1)
    assert got == ["s3", "s4", "s5", "s6"]


# ---- render_focused_patch_context: executable rules ----

def test_exec_render_small_source_full_numbered():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context("x = 1\ndef f():\n    return x\n", {"f": [2, 3]}, ["f"], threshold_bytes=100)
    assert got == "   1| x = 1\n   2| def f():\n   3|     return x"


def test_exec_render_large_source_focused():
    from llt.patch_focus import render_focused_patch_context
    src = "import os\ndef unused():\n    return 0\n# gap\ndef target():\n    return 1\n"
    spans = {"unused": [2, 3], "target": [5, 6]}
    got = render_focused_patch_context(src, spans, ["target"], threshold_bytes=10)
    assert got == (
        "SYMBOL INDEX:\n  unused (L2-L3): def unused():\n  target (L5-L6): def target():\n\n"
        "FOCUSED SOURCE:\n   1| import os\n  ... [3 lines omitted] ...\n   5| def target():\n   6|     return 1"
    )


# ---- render_focused_patch_context: R2 ----

def test_render_default_threshold_16383_is_full():
    from llt.patch_focus import render_focused_patch_context
    src = "a\n" + "#" * (16383 - 2)
    assert len(src.encode("utf-8")) == 16383
    got = render_focused_patch_context(src, {"f": [1, 1]}, ["f"])
    assert got == "   1| a\n   2| " + "#" * (16383 - 2)


def test_render_default_threshold_16384_is_focused():
    from llt.patch_focus import render_focused_patch_context
    src = "a\n" + "#" * (16384 - 2)
    assert len(src.encode("utf-8")) == 16384
    got = render_focused_patch_context(src, {"f": [1, 1]}, ["f"])
    assert got == "SYMBOL INDEX:\n  f (L1-L1): a\n\nFOCUSED SOURCE:\n   1| a\n" + _omit(1)


def test_render_threshold_counts_utf8_bytes():
    from llt.patch_focus import render_focused_patch_context
    src = "é = 1\n"
    assert len(src) == 6 and len(src.encode("utf-8")) == 7
    got = render_focused_patch_context(src, {"f": [1, 1]}, ["f"], threshold_bytes=7)
    assert got == "SYMBOL INDEX:\n  f (L1-L1): é = 1\n\nFOCUSED SOURCE:\n   1| é = 1"
    full = render_focused_patch_context(src, {"f": [1, 1]}, ["f"], threshold_bytes=8)
    assert full == "   1| é = 1"


def test_render_empty_focus_returns_full_even_when_large():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(3), {"f": [1, 2]}, [], threshold_bytes=1)
    assert got == "   1| l1\n   2| l2\n   3| l3"


def test_render_none_focus_returns_full():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(2), {"f": [1, 2]}, None, threshold_bytes=1)
    assert got == "   1| l1\n   2| l2"


def test_render_unknown_focus_names_return_full():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(2), {"f": [1, 2]}, ["nope"], threshold_bytes=1)
    assert got == "   1| l1\n   2| l2"


def test_render_empty_spans_return_full():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(2), {}, ["f"], threshold_bytes=1)
    assert got == "   1| l1\n   2| l2"


def test_render_empty_and_none_source():
    from llt.patch_focus import render_focused_patch_context
    assert render_focused_patch_context("", {"f": [1, 1]}, ["f"], threshold_bytes=100) == ""
    assert render_focused_patch_context(None, {"f": [1, 1]}, ["f"], threshold_bytes=100) == ""
    assert render_focused_patch_context(None, {}, [], threshold_bytes=100) == ""


def test_render_unknown_focus_names_ignored_when_mixed():
    from llt.patch_focus import render_focused_patch_context
    src = "import os\ndef unused():\n    return 0\n# gap\ndef target():\n    return 1\n"
    spans = {"unused": [2, 3], "target": [5, 6]}
    a = render_focused_patch_context(src, spans, ["nope", "target"], threshold_bytes=10)
    b = render_focused_patch_context(src, spans, ["target"], threshold_bytes=10)
    assert a == b and a.startswith("SYMBOL INDEX:")


def test_render_signature_sliced_to_100_chars_after_strip():
    from llt.patch_focus import render_focused_patch_context
    line = "    " + "y" * 150
    got = render_focused_patch_context(line, {"f": [1, 1]}, ["f"], threshold_bytes=1)
    assert got == f"SYMBOL INDEX:\n  f (L1-L1): {'y' * 100}\n\nFOCUSED SOURCE:\n   1| {line}"


def test_render_signature_blank_when_start_out_of_bounds():
    from llt.patch_focus import render_focused_patch_context
    spans = {"f": [1, 1], "ghost": [50, 60], "zero": [0, 0]}
    got = render_focused_patch_context("a\nb", spans, ["f"], threshold_bytes=1)
    assert got == (
        "SYMBOL INDEX:\n  zero (L0-L0): \n  f (L1-L1): a\n  ghost (L50-L60): \n\n"
        "FOCUSED SOURCE:\n   1| a\n" + _omit(1)
    )


def test_render_index_sorted_numerically_then_end_then_name():
    from llt.patch_focus import render_focused_patch_context
    spans = {"z": [10, 10], "y": [2, 5], "x": [2, 3]}
    got = render_focused_patch_context(_src(12), spans, ["x"], threshold_bytes=1)
    expected = _focused(
        ["  x (L2-L3): l2", "  y (L2-L5): l2", "  z (L10-L10): l10"],
        [_num(1), _num(2), _num(3), _omit(9)],
    )
    assert got == expected


def test_render_index_name_breaks_full_tie():
    from llt.patch_focus import render_focused_patch_context
    spans = {"z": [1, 1], "a": [1, 1]}
    got = render_focused_patch_context(_src(1), spans, ["a"], threshold_bytes=1)
    assert got == _focused(["  a (L1-L1): l1", "  z (L1-L1): l1"], [_num(1)])


def test_render_no_header_when_earliest_symbol_starts_at_line_one():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(10), {"f": [1, 2]}, ["f"], threshold_bytes=1)
    assert got == _focused(["  f (L1-L2): l1"], [_num(1), _num(2), _omit(8)])


def test_render_leading_header_before_first_symbol_merges():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(20), {"f": [10, 11]}, ["f"], threshold_bytes=1)
    body = [_num(i) for i in range(1, 12)] + [_omit(9)]
    assert got == _focused(["  f (L10-L11): l10"], body)


def test_render_header_capped_at_60_lines():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(120), {"f": [100, 101]}, ["f"], threshold_bytes=1)
    body = [_num(i) for i in range(1, 61)] + [_omit(39), _num(100), _num(101), _omit(19)]
    assert got == _focused(["  f (L100-L101): l100"], body)


def test_render_header_cap_boundary_65():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(70), {"f": [65, 65]}, ["f"], threshold_bytes=1)
    body = [_num(i) for i in range(1, 61)] + [_omit(4), _num(65), _omit(5)]
    assert got == _focused(["  f (L65-L65): l65"], body)


def test_render_header_uses_earliest_symbol_not_focus():
    from llt.patch_focus import render_focused_patch_context
    spans = {"a": [5, 6], "b": [20, 21]}
    got = render_focused_patch_context(_src(30), spans, ["b"], threshold_bytes=1)
    body = [_num(i) for i in range(1, 5)] + [_omit(15), _num(20), _num(21), _omit(9)]
    assert got == _focused(["  a (L5-L6): l5", "  b (L20-L21): l20"], body)


def test_render_focus_order_irrelevant():
    from llt.patch_focus import render_focused_patch_context
    spans = {"a": [1, 1], "b": [10, 10]}
    x = render_focused_patch_context(_src(12), spans, ["a", "b"], threshold_bytes=1)
    y = render_focused_patch_context(_src(12), spans, ["b", "a"], threshold_bytes=1)
    assert x == y
    assert x == _focused(
        ["  a (L1-L1): l1", "  b (L10-L10): l10"],
        [_num(1), _omit(8), _num(10), _omit(2)],
    )


def test_render_ranges_one_line_gap_merged():
    from llt.patch_focus import render_focused_patch_context
    spans = {"a": [1, 1], "b": [3, 3]}
    got = render_focused_patch_context(_src(5), spans, ["a", "b"], threshold_bytes=1)
    assert got == _focused(
        ["  a (L1-L1): l1", "  b (L3-L3): l3"],
        [_num(1), _num(2), _num(3), _omit(2)],
    )


def test_render_ranges_adjacent_merged():
    from llt.patch_focus import render_focused_patch_context
    spans = {"a": [1, 1], "b": [2, 2]}
    got = render_focused_patch_context(_src(3), spans, ["a", "b"], threshold_bytes=1)
    assert got == _focused(
        ["  a (L1-L1): l1", "  b (L2-L2): l2"],
        [_num(1), _num(2), _omit(1)],
    )


def test_render_ranges_two_line_gap_gets_banner():
    from llt.patch_focus import render_focused_patch_context
    spans = {"a": [1, 1], "b": [4, 4]}
    got = render_focused_patch_context(_src(5), spans, ["a", "b"], threshold_bytes=1)
    assert got == _focused(
        ["  a (L1-L1): l1", "  b (L4-L4): l4"],
        [_num(1), _omit(2), _num(4), _omit(1)],
    )


def test_render_overlapping_ranges_merge():
    from llt.patch_focus import render_focused_patch_context
    spans = {"a": [1, 4], "b": [3, 6]}
    got = render_focused_patch_context(_src(6), spans, ["a", "b"], threshold_bytes=1)
    assert got == _focused(
        ["  a (L1-L4): l1", "  b (L3-L6): l3"],
        [_num(i) for i in range(1, 7)],
    )


def test_render_end_clamped_to_line_count_no_trailing_banner():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(3), {"f": [2, 99]}, ["f"], threshold_bytes=1)
    assert got == _focused(["  f (L2-L99): l2"], [_num(1), _num(2), _num(3)])


def test_render_start_clamped_to_one():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(5), {"f": [-3, 2]}, ["f"], threshold_bytes=1)
    assert got == _focused(["  f (L-3-L2): "], [_num(1), _num(2), _omit(3)])


def test_render_trailing_omission_banner_counts_remaining():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(10), {"f": [1, 3]}, ["f"], threshold_bytes=1)
    assert got == _focused(["  f (L1-L3): l1"], [_num(1), _num(2), _num(3), _omit(7)])


def test_render_numbering_width_four_right_aligned():
    from llt.patch_focus import render_focused_patch_context
    got = render_focused_patch_context(_src(12), {"f": [1, 12]}, ["f"], threshold_bytes=1)
    lines = got.split("FOCUSED SOURCE:\n")[1].split("\n")
    assert lines[0] == "   1| l1"
    assert lines[9] == "  10| l10"
    assert len(lines) == 12
