"""Spec tests for llt.patch_ops (contracts.md, section patch_ops, rules R1 to R4).

The module is imported inside each test so collection succeeds before it exists.
"""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _raises(fn, message):
    with pytest.raises(ValueError) as exc:
        fn()
    assert str(exc.value) == message


# ---------------------------------------------------------------- R1 parse


def test_parse_empty_text_returns_empty_list():
    from llt.patch_ops import parse_patch_ops

    assert parse_patch_ops("") == []


def test_parse_plain_fenced_code_without_header_returns_empty_list():
    from llt.patch_ops import parse_patch_ops

    assert parse_patch_ops("```python\ndef plain():\n    return 1\n```") == []


def test_parse_blank_body_is_dropped():
    from llt.patch_ops import parse_patch_ops

    assert parse_patch_ops("=== REPLACE: empty ===\n   \n=== END ===") == []


def test_parse_commented_header_with_inner_fence():
    from llt.patch_ops import parse_patch_ops

    text = (
        "# === REPLACE: foo ===\n```python\ndef foo():\n    return 1\n```\n# === END ==="
    )
    assert parse_patch_ops(text) == [
        {"op": "REPLACE", "target": "foo", "body": "def foo():\n    return 1\n"}
    ]


def test_parse_r1_outer_fence_is_peeled_when_it_contains_a_header():
    from llt.patch_ops import parse_patch_ops

    text = "```\n=== REPLACE: foo ===\ndef foo():\n    return 1\n=== END ===\n```"
    assert parse_patch_ops(text) == [
        {"op": "REPLACE", "target": "foo", "body": "def foo():\n    return 1\n"}
    ]


def test_parse_r1_multiple_ops_slash_comment_space_separator_and_quoted_target():
    from llt.patch_ops import parse_patch_ops

    text = (
        "// === ADD_AFTER `Box.inner` ===\n"
        "def extra():\n    return 2\n"
        "// === END ===\n"
        "=== ADD_IMPORT: top ===\n"
        "import sys\n"
        "=== END ===\n"
        "=== replace: \"bar\" ===\n"
        "def bar():\n    return 3\n"
        "=== END ===\n"
    )
    got = parse_patch_ops(text)
    assert got[0] == {
        "op": "ADD_AFTER",
        "target": "Box.inner",
        "body": "def extra():\n    return 2\n",
    }
    assert got[1] == {"op": "ADD_IMPORT", "target": "top", "body": "import sys\n"}
    assert len(got) == 3
    assert got[2]["target"] == "bar"
    assert got[2]["body"] == "def bar():\n    return 3\n"


def test_parse_r1_hidden_surrounding_prose_is_ignored_and_blank_edges_stripped():
    from llt.patch_ops import parse_patch_ops

    text = (
        "Here is the patch:\n"
        "=== REPLACE: foo ===\n\n"
        "def foo():\n    return 1\n\n"
        "=== END ===\n"
        "Thanks.\n"
    )
    assert parse_patch_ops(text) == [
        {"op": "REPLACE", "target": "foo", "body": "def foo():\n    return 1\n"}
    ]


# ---------------------------------------------------------------- R2 spans


def test_spans_empty_source_returns_empty_dict():
    from llt.patch_ops import python_symbol_spans

    assert python_symbol_spans("") == {}


def test_spans_syntax_error_returns_empty_dict():
    from llt.patch_ops import python_symbol_spans

    assert python_symbol_spans("def broken(:") == {}


def test_spans_functions_classes_methods_and_decorators():
    from llt.patch_ops import python_symbol_spans

    source = (
        '"""Doc."""\nimport os\n\n@dec\ndef alpha(x):\n    return x + 1\n\n'
        "class Box:\n    @staticmethod\n    def inner(y):\n        return y * 2\n\n"
        "async def run_async():\n    return 3\n"
    )
    assert python_symbol_spans(source) == {
        "alpha": [4, 6],
        "Box": [8, 11],
        "Box.inner": [9, 11],
        "run_async": [13, 14],
    }


def test_spans_r2_hidden_whitespace_only_and_nested_function_excluded():
    from llt.patch_ops import python_symbol_spans

    assert python_symbol_spans("   \n\n") == {}
    source = "def outer():\n    def inner():\n        return 1\n    return inner\n"
    assert python_symbol_spans(source) == {"outer": [1, 4]}


# ---------------------------------------------------------------- R3 apply


def test_apply_single_line_add_after_then_replace_ordering():
    from llt.patch_ops import apply_patch_ops

    ops = [
        {"op": "ADD_AFTER", "target": "solo", "body": "def after_solo():\n    return 3\n"},
        {"op": "REPLACE", "target": "solo", "body": "def solo():\n    return 2\n"},
    ]
    out = apply_patch_ops("def solo(): return 1\n", ops, {"solo": [1, 1]})
    assert out == "def solo():\n    return 2\n\ndef after_solo():\n    return 3\n"


def test_apply_import_inserted_after_module_docstring():
    from llt.patch_ops import apply_patch_ops

    source = '"""Header."""\nX = 1\ndef f():\n    return X\n'
    ops = [{"op": "ADD_IMPORT", "target": "top", "body": "import sys\n"}]
    assert apply_patch_ops(source, ops, {"f": [3, 4]}) == (
        '"""Header."""\nimport sys\nX = 1\ndef f():\n    return X\n'
    )


def test_apply_import_for_javascript_source_falls_back_to_line_zero():
    from llt.patch_ops import apply_patch_ops

    source = "export function f() { return 1; }\n"
    ops = [{"op": "ADD_IMPORT", "target": "top", "body": "import fs from 'node:fs';\n"}]
    assert apply_patch_ops(source, ops, {"f": [1, 1]}) == (
        "import fs from 'node:fs';\nexport function f() { return 1; }\n"
    )


def test_apply_r3_replace_reindents_to_target_indent_keeping_relative_depth():
    from llt.patch_ops import apply_patch_ops

    source = "class A:\n    def m(self):\n        return 1\n"
    ops = [
        {
            "op": "REPLACE",
            "target": "A.m",
            "body": "def m(self):\n    if self:\n        return 2\n    return 3\n",
        }
    ]
    assert apply_patch_ops(source, ops, {"A.m": [2, 3]}) == (
        "class A:\n    def m(self):\n        if self:\n            return 2\n"
        "        return 3\n"
    )


def test_apply_r3_add_after_inserts_blank_line_then_reindented_body():
    from llt.patch_ops import apply_patch_ops

    source = "class A:\n    def m(self):\n        return 1\n\ndef b():\n    return 2\n"
    ops = [{"op": "ADD_AFTER", "target": "A.m", "body": "def n(self):\n    return 9\n"}]
    assert apply_patch_ops(source, ops, {"A.m": [2, 3], "b": [5, 6]}) == (
        "class A:\n    def m(self):\n        return 1\n\n    def n(self):\n"
        "        return 9\n\ndef b():\n    return 2\n"
    )


def test_apply_r3_multiple_ops_apply_bottom_up_without_shifting_spans():
    from llt.patch_ops import apply_patch_ops

    source = "def a():\n    return 1\n\ndef b():\n    return 2\n"
    ops = [
        {"op": "REPLACE", "target": "a", "body": "def a():\n    x = 1\n    return x\n"},
        {"op": "REPLACE", "target": "b", "body": "def b():\n    return 20\n"},
    ]
    assert apply_patch_ops(source, ops, {"a": [1, 2], "b": [4, 5]}) == (
        "def a():\n    x = 1\n    return x\n\ndef b():\n    return 20\n"
    )


def test_apply_r3_import_dedupes_against_existing_and_follows_import_block():
    from llt.patch_ops import apply_patch_ops

    source = "import os\nfrom sys import path\nX = 1\n"
    ops = [{"op": "ADD_IMPORT", "target": "top", "body": "import os\nimport json\n"}]
    assert apply_patch_ops(source, ops, {"X": [3, 3]}) == (
        "import os\nfrom sys import path\nimport json\nX = 1\n"
    )


def test_apply_r3_import_without_existing_imports_goes_to_top():
    from llt.patch_ops import apply_patch_ops

    ops = [{"op": "ADD_IMPORT", "target": "top", "body": "import sys\n"}]
    assert apply_patch_ops("X = 1\n", ops, {"X": [1, 1]}) == "import sys\nX = 1\n"


def test_apply_r3_output_is_always_newline_terminated():
    from llt.patch_ops import apply_patch_ops

    ops = [{"op": "REPLACE", "target": "a", "body": "def a():\n    return 2\n"}]
    out = apply_patch_ops("def a():\n    return 1", ops, {"a": [1, 2]})
    assert out == "def a():\n    return 2\n"


# ---------------------------------------------------------------- R4 errors

SRC = "def a():\n    return 1\n"
GOOD = {"op": "REPLACE", "target": "a", "body": "def a():\n    return 2\n"}


def test_apply_r4_no_ops():
    from llt.patch_ops import apply_patch_ops

    _raises(lambda: apply_patch_ops(SRC, [], {"a": [1, 2]}), "no patch operations supplied")


def test_apply_r4_unknown_target():
    from llt.patch_ops import apply_patch_ops

    ops = [{"op": "REPLACE", "target": "missing", "body": "def missing():\n    return 2\n"}]
    _raises(
        lambda: apply_patch_ops(SRC, ops, {"a": [1, 2]}),
        "unknown patch target: missing",
    )


def test_apply_r4_duplicate_replace():
    from llt.patch_ops import apply_patch_ops

    ops = [
        GOOD,
        {"op": "REPLACE", "target": "a", "body": "def a():\n    return 3\n"},
    ]
    _raises(
        lambda: apply_patch_ops(SRC, ops, {"a": [1, 2]}),
        "duplicate REPLACE for target: a",
    )


def test_apply_r4_non_dict_op():
    from llt.patch_ops import apply_patch_ops

    _raises(
        lambda: apply_patch_ops(SRC, ["REPLACE a"], {"a": [1, 2]}),
        "patch operation must be a dict",
    )


def test_apply_r4_empty_body():
    from llt.patch_ops import apply_patch_ops

    ops = [{"op": "REPLACE", "target": "a", "body": "  \n"}]
    _raises(lambda: apply_patch_ops(SRC, ops, {"a": [1, 2]}), "empty patch body for REPLACE")


def test_apply_r4_unsupported_op():
    from llt.patch_ops import apply_patch_ops

    ops = [{"op": "DELETE", "target": "a", "body": "x = 1\n"}]
    _raises(lambda: apply_patch_ops(SRC, ops, {"a": [1, 2]}), "unsupported patch op: DELETE")


@pytest.mark.parametrize(
    "span",
    [[0, 2], [2, 1], [1, 3]],
    ids=["start_zero", "start_after_end", "end_past_len"],
)
def test_apply_r4_invalid_span(span):
    from llt.patch_ops import apply_patch_ops

    _raises(
        lambda: apply_patch_ops(SRC, [GOOD], {"a": span}),
        "invalid span for target: a",
    )


# ------------------------------------------------ hardening (card t11)

_SRC = '''"""Doc."""
import os

LIMIT = 5
NAME: str = "a"
__all__ = ["f"]


def f(x):
    """Doc."""
    return x


class C:
    def m(self, a,
          b):
        return a
'''


def test_parse_tool_call_recovery():
    from llt.patch_ops import parse_patch_ops

    text = "<tool_call>REPLACE: f\ndef f(x):\n    return 2\n</tool_call>\n"
    assert parse_patch_ops(text) == [{"op": "REPLACE", "target": "f", "body": "def f(x):\n    return 2\n"}]


def test_parse_skips_placeholder_targets():
    from llt.patch_ops import parse_patch_ops

    text = "=== REPLACE: <qualname> ===\nx = 1\n=== REPLACE: f ===\ny = 2\n=== END ==="
    assert [o["target"] for o in parse_patch_ops(text)] == ["f"]


def test_parse_replace_imports_defaults_target():
    from llt.patch_ops import parse_patch_ops

    ops = parse_patch_ops("=== REPLACE_IMPORTS ===\nimport sys\n=== END ===")
    assert ops == [{"op": "REPLACE_IMPORTS", "target": "imports", "body": "import sys\n"}]


def test_spans_include_assignments():
    from llt.patch_ops import python_symbol_spans

    spans = python_symbol_spans(_SRC)
    assert spans["LIMIT"] == [4, 4]
    assert spans["NAME"] == [5, 5]
    assert "__all__" not in spans
    assert "LIMIT" not in python_symbol_spans(_SRC, include_assignments=False)


def test_replace_constant():
    from llt.patch_ops import apply_patch_ops, python_symbol_spans

    out = apply_patch_ops(_SRC, [{"op": "REPLACE", "target": "LIMIT", "body": "LIMIT = 9\n"}],
                          python_symbol_spans(_SRC))
    assert "LIMIT = 9" in out and "LIMIT = 5" not in out


def test_body_only_replace_heals_function_and_method():
    from llt.patch_ops import apply_patch_ops, python_symbol_spans

    ops = [
        {"op": "REPLACE", "target": "f", "body": "return x + 1\n"},
        {"op": "REPLACE", "target": "C.m", "body": "return b\n"},
    ]
    out = apply_patch_ops(_SRC, ops, python_symbol_spans(_SRC))
    compile(out, "x", "exec")
    assert "def f(x):\n    return x + 1\n" in out
    assert "          b):\n        return b\n" in out
    assert '"""Doc."""\n    return x + 1' not in out


def test_full_replace_not_healed():
    from llt.patch_ops import apply_patch_ops, python_symbol_spans

    out = apply_patch_ops(_SRC, [{"op": "REPLACE", "target": "f", "body": "def f(y):\n    return y\n"}],
                          python_symbol_spans(_SRC))
    assert "def f(y):\n    return y\n" in out and "def f(x)" not in out


def test_replace_imports_after_docstring():
    from llt.patch_ops import apply_patch_ops, python_symbol_spans

    out = apply_patch_ops(_SRC, [{"op": "REPLACE_IMPORTS", "target": "imports",
                                  "body": "import os\nimport sys\n"}], python_symbol_spans(_SRC))
    assert out.startswith('"""Doc."""\nimport os\nimport sys\n\nLIMIT = 5')


def test_allow_append_new():
    import pytest
    from llt.patch_ops import apply_patch_ops, python_symbol_spans

    spans = python_symbol_spans(_SRC)
    ops = [{"op": "REPLACE", "target": "g", "body": "def g():\n    return 1\n"},
           {"op": "REPLACE", "target": "C.n", "body": "def n(self):\n    return 2\n"}]
    with pytest.raises(ValueError):
        apply_patch_ops(_SRC, ops, spans)
    out = apply_patch_ops(_SRC, ops, spans, allow_append_new=True)
    compile(out, "x", "exec")
    assert out.rstrip().endswith("def g():\n    return 1")
    assert "    def n(self):\n        return 2\n" in out


# ------------------------------------------------ comment-leading bodies (card t21)

def test_body_only_replace_with_leading_comment_is_healed():
    from llt.patch_ops import apply_patch_ops, python_symbol_spans

    body = "# bump the value\n# second note\nreturn x + 1\n"
    out = apply_patch_ops(_SRC, [{"op": "REPLACE", "target": "f", "body": body}],
                          python_symbol_spans(_SRC))
    compile(out, "x", "exec")
    assert "def f(x):\n    # bump the value\n    # second note\n    return x + 1\n" in out
    assert out.count("def f(") == 1


def test_method_body_only_with_leading_comment_keeps_multiline_signature():
    from llt.patch_ops import apply_patch_ops, python_symbol_spans

    body = "# pick b\nreturn b\n"
    out = apply_patch_ops(_SRC, [{"op": "REPLACE", "target": "C.m", "body": body}],
                          python_symbol_spans(_SRC))
    compile(out, "x", "exec")
    assert "          b):\n        # pick b\n        return b\n" in out


def test_comment_leading_full_def_is_not_healed():
    from llt.patch_ops import apply_patch_ops, python_symbol_spans

    body = "# new signature\ndef f(y):\n    return y\n"
    out = apply_patch_ops(_SRC, [{"op": "REPLACE", "target": "f", "body": body}],
                          python_symbol_spans(_SRC))
    compile(out, "x", "exec")
    assert "def f(y):\n    return y\n" in out
    assert "def f(x)" not in out
    assert out.count("def f(") == 1


def test_comment_only_body_is_not_healed_into_function():
    from llt.patch_ops import _heal_body_only

    lines = _SRC.splitlines()
    assert _heal_body_only(lines, 10, 12, "# just a comment\n") is None
