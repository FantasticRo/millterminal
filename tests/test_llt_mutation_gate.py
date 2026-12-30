"""Spec tests for llt.mutation_gate.

Contract: kanban/plans/llt-100x-builder/contracts.md, section mutation_gate.
The module is imported inside each test so collection succeeds before it exists.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

GATE_SRC = (
    "def gate(x: int, ok: bool) -> int:\n"
    "    if x == 0 and ok:\n"
    "        return 10\n"
    "    return x\n"
)


# ---- Executable rules (one test per bullet) ----

def test_exec_empty_source():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("", max_count=4) == []


def test_exec_none_source():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants(None, max_count=4) == []


def test_exec_max_count_zero():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def f(): return 1", max_count=0) == []


def test_exec_syntax_error():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def broken(:", max_count=4) == []


def test_exec_return_none_only():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def noop():\n    return None\n", max_count=4) == []


def test_exec_return_int_single():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def f(): return 1", max_count=1) == [
        {"kind": "return_int", "line": 1, "source": "def f():\n    return 2\n"}
    ]


def test_exec_return_none_for_string():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def s(): return 'hi'", max_count=2) == [
        {"kind": "return_none", "line": 1, "source": "def s():\n    return None\n"}
    ]


def test_exec_gate_kinds_in_preorder():
    from llt.mutation_gate import sample_ast_mutants
    kinds = [m["kind"] for m in sample_ast_mutants(GATE_SRC, max_count=10)]
    assert kinds == ["boolop", "compare", "return_int", "return_none"]


# ---- R1 hidden coverage ----

def test_r1_gate_full_mutants():
    from llt.mutation_gate import sample_ast_mutants
    out = sample_ast_mutants(GATE_SRC, max_count=10)
    assert out == [
        {"kind": "boolop", "line": 2,
         "source": "def gate(x: int, ok: bool) -> int:\n    if x == 0 or ok:\n        return 10\n    return x\n"},
        {"kind": "compare", "line": 2,
         "source": "def gate(x: int, ok: bool) -> int:\n    if x != 0 and ok:\n        return 10\n    return x\n"},
        {"kind": "return_int", "line": 3,
         "source": "def gate(x: int, ok: bool) -> int:\n    if x == 0 and ok:\n        return 11\n    return x\n"},
        {"kind": "return_none", "line": 4,
         "source": "def gate(x: int, ok: bool) -> int:\n    if x == 0 and ok:\n        return 10\n    return None\n"},
    ]


@pytest.mark.parametrize("op,flipped", [
    ("==", "!="), ("!=", "=="), ("<", ">="), (">=", "<"), (">", "<="), ("<=", ">"),
])
def test_r1_compare_flip_all_six(op, flipped):
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants(f"r = a {op} b") == [
        {"kind": "compare", "line": 1, "source": f"r = a {flipped} b\n"}
    ]


def test_r1_boolop_and_to_or():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("r = a and b") == [
        {"kind": "boolop", "line": 1, "source": "r = a or b\n"}
    ]


def test_r1_boolop_or_to_and():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("r = a or b") == [
        {"kind": "boolop", "line": 1, "source": "r = a and b\n"}
    ]


def test_r1_return_bool_true_to_false():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def f(): return True") == [
        {"kind": "return_bool", "line": 1, "source": "def f():\n    return False\n"}
    ]


def test_r1_return_bool_false_to_true():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def f(): return False") == [
        {"kind": "return_bool", "line": 1, "source": "def f():\n    return True\n"}
    ]


def test_r1_return_int_zero_and_bool_is_not_int():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def f(): return 0") == [
        {"kind": "return_int", "line": 1, "source": "def f():\n    return 1\n"}
    ]
    assert [m["kind"] for m in sample_ast_mutants("def f(): return True")] == ["return_bool"]


def test_r1_return_none_for_expression_and_line():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def f(x):\n    y = 1\n    return x + y\n") == [
        {"kind": "return_none", "line": 3,
         "source": "def f(x):\n    y = 1\n    return None\n"}
    ]


def test_r1_default_max_count_caps_at_four_on_five_sites():
    from llt.mutation_gate import sample_ast_mutants
    src = "def f():\n" + "".join(f"    return {i}\n" for i in range(1, 6))
    out = sample_ast_mutants(src)
    assert len(out) == 4
    assert [m["line"] for m in out] == [2, 3, 4, 5]
    assert all(m["kind"] == "return_int" for m in out)
    assert out[0]["source"].startswith("def f():\n    return 2\n    return 2\n")


def test_r1_explicit_max_count_limits_output():
    from llt.mutation_gate import sample_ast_mutants
    src = "a = x == y\nb = x < y\nc = x > y\n"
    assert [m["line"] for m in sample_ast_mutants(src, max_count=2)] == [1, 2]
    assert len(sample_ast_mutants(src, max_count=10)) == 3


def test_r1_mutants_are_dicts_with_exact_keys():
    from llt.mutation_gate import sample_ast_mutants
    out = sample_ast_mutants("def f(): return 1")
    assert isinstance(out, list)
    assert set(out[0]) == {"kind", "line", "source"}
    assert isinstance(out[0]["line"], int)


# ---- R2 hidden coverage ----

def test_r2_whitespace_only_source():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("   \n\t\n") == []


def test_r2_negative_max_count():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def f(): return 1", max_count=-3) == []


def test_r2_chained_comparison_skipped():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("r = 0 < x < 10") == []


def test_r2_bare_return_has_no_mutants():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("def f():\n    return\n") == []


def test_r2_source_without_mutable_sites():
    from llt.mutation_gate import sample_ast_mutants
    assert sample_ast_mutants("x = 1\n") == []
