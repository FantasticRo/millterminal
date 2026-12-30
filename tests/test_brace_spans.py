"""Spec tests for llt.brace_spans (contracts.md, section brace_spans).

The module under test is imported inside each test so that collection
succeeds before the implementation exists.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# ---------------------------------------------------------------- masking (R1)

def test_mask_empty_and_none_return_empty_string():
    from llt.brace_spans import mask_brace_comments_and_strings

    assert mask_brace_comments_and_strings("") == ""
    assert mask_brace_comments_and_strings(None) == ""


def test_mask_csharp_verbatim_string_masked_backtick_preserved():
    from llt.brace_spans import mask_brace_comments_and_strings

    src = 'var a = @"{x}"; var b = `;'
    assert mask_brace_comments_and_strings(src) == "var a =       ; var b = `;"
    assert mask_brace_comments_and_strings(src, is_csharp=True) == "var a =       ; var b = `;"


def test_mask_js_template_string_masked():
    from llt.brace_spans import mask_brace_comments_and_strings

    out = mask_brace_comments_and_strings("const a = `{x}`;", is_csharp=False)
    assert out == "const a =      ;"


def test_mask_js_does_not_treat_at_quote_as_verbatim():
    from llt.brace_spans import mask_brace_comments_and_strings

    out = mask_brace_comments_and_strings('x = @"{y}";', is_csharp=False)
    assert "@" in out
    assert len(out) == len('x = @"{y}";')


def test_mask_line_comment_replaced_with_spaces_same_length():
    from llt.brace_spans import mask_brace_comments_and_strings

    src = "int a; // { brace\nint b;"
    out = mask_brace_comments_and_strings(src)
    assert len(out) == len(src)
    assert "{" not in out
    assert out.startswith("int a; ")
    assert out.endswith("\nint b;")


def test_mask_block_comment_preserves_newlines_at_offsets():
    from llt.brace_spans import mask_brace_comments_and_strings

    src = "a /* x {\n y }\n z */ b"
    out = mask_brace_comments_and_strings(src)
    assert len(out) == len(src)
    assert [i for i, c in enumerate(out) if c == "\n"] == [i for i, c in enumerate(src) if c == "\n"]
    assert "{" not in out and "}" not in out
    assert out.startswith("a ") and out.endswith(" b")


def test_mask_double_quoted_string_with_escape():
    from llt.brace_spans import mask_brace_comments_and_strings

    src = 'var s = "a\\"{b";'
    out = mask_brace_comments_and_strings(src)
    assert out == "var s = " + " " * len('"a\\"{b"') + ";"


def test_mask_single_quoted_char_with_escape():
    from llt.brace_spans import mask_brace_comments_and_strings

    src = "char c = '\\'';"
    out = mask_brace_comments_and_strings(src)
    assert out == "char c = " + " " * len("'\\''") + ";"
    src2 = "char c = '{';"
    assert mask_brace_comments_and_strings(src2) == "char c = " + "   " + ";"


def test_mask_verbatim_string_doubled_quote_escape_and_newline():
    from llt.brace_spans import mask_brace_comments_and_strings

    src = 'x = @"a""{b\n}"; y'
    out = mask_brace_comments_and_strings(src)
    assert len(out) == len(src)
    assert "{" not in out and "}" not in out
    assert [i for i, c in enumerate(out) if c == "\n"] == [i for i, c in enumerate(src) if c == "\n"]
    assert out.endswith("; y")


def test_mask_string_containing_comment_markers():
    from llt.brace_spans import mask_brace_comments_and_strings

    src = 'a = "//x"; b = 1;'
    out = mask_brace_comments_and_strings(src)
    assert out == "a = " + " " * 5 + "; b = 1;"


def test_mask_js_template_multiline_preserves_newline():
    from llt.brace_spans import mask_brace_comments_and_strings

    src = "const t = `a\n{b}`;\n"
    out = mask_brace_comments_and_strings(src, is_csharp=False)
    assert len(out) == len(src)
    assert out.count("\n") == 2
    assert "{" not in out


# ------------------------------------------------------------ C# spans (R1)

def test_spans_empty_and_none_return_empty_dict():
    from llt.brace_spans import brace_symbol_spans

    assert brace_symbol_spans("") == {}
    assert brace_symbol_spans(None) == {}


def test_spans_csharp_top_level_attribute_included_in_start():
    from llt.brace_spans import brace_symbol_spans

    src = "[Flags]\npublic class TopAttr {\n  public int Run() { return 1; }\n}\n"
    assert brace_symbol_spans(src) == {"TopAttr": [1, 4], "TopAttr.Run": [3, 3]}


def test_spans_csharp_member_attribute_included_in_start():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "public class C {\n"
        "  [Test]\n"
        "  [Obsolete(\"x\")]\n"
        "  public void Go() {\n"
        "    int a = 1;\n"
        "  }\n"
        "}\n"
    )
    assert brace_symbol_spans(src) == {"C": [1, 7], "C.Go": [2, 6]}


def test_spans_csharp_attribute_separated_by_blank_line_not_included():
    from llt.brace_spans import brace_symbol_spans

    src = "[Flags]\n\npublic class Sep {\n}\n"
    assert brace_symbol_spans(src) == {"Sep": [3, 4]}


def test_spans_csharp_nested_classes_qualified_names():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "public class Outer {\n"
        "  public class Inner {\n"
        "    public void Act() { }\n"
        "  }\n"
        "}\n"
    )
    expected = {"Outer": [1, 5], "Outer.Inner": [2, 4], "Outer.Inner.Act": [3, 3]}
    assert brace_symbol_spans(src, "csharp") == expected
    assert brace_symbol_spans(src) == expected


def test_spans_csharp_profile_name_case_insensitive_and_none_defaults_to_csharp():
    from llt.brace_spans import brace_symbol_spans

    src = "[Flags]\npublic class TopAttr {\n  public int Run() { return 1; }\n}\n"
    expected = {"TopAttr": [1, 4], "TopAttr.Run": [3, 3]}
    assert brace_symbol_spans(src, "CSharp") == expected
    assert brace_symbol_spans(src, None) == expected


def test_spans_csharp_struct_record_interface_types():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "public struct S {\n"
        "}\n"
        "public record R {\n"
        "}\n"
        "public interface I {\n"
        "}\n"
    )
    assert brace_symbol_spans(src) == {"S": [1, 2], "R": [3, 4], "I": [5, 6]}


def test_spans_csharp_sibling_types_do_not_inherit_stack():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "class A {\n"
        "  void M() { }\n"
        "}\n"
        "class B {\n"
        "  void N() { }\n"
        "}\n"
    )
    assert brace_symbol_spans(src) == {
        "A": [1, 3],
        "A.M": [2, 2],
        "B": [4, 6],
        "B.N": [5, 5],
    }


def test_spans_csharp_constructor_recorded():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "public class Widget {\n"
        "  public Widget(int a) {\n"
        "    this.a = a;\n"
        "  }\n"
        "}\n"
    )
    assert brace_symbol_spans(src) == {"Widget": [1, 5], "Widget.Widget": [2, 4]}


def test_spans_csharp_abstract_and_interface_methods_skipped():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "public abstract class Base {\n"
        "  public abstract void Must();\n"
        "  public void Does() { }\n"
        "}\n"
    )
    assert brace_symbol_spans(src) == {"Base": [1, 4], "Base.Does": [3, 3]}


def test_spans_csharp_control_keywords_skipped():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "class K {\n"
        "  void M() {\n"
        "    if (a) { x(); }\n"
        "    for (;;) { }\n"
        "    foreach (var v in z) { }\n"
        "    while (b) { }\n"
        "    switch (c) { }\n"
        "    try { } catch (Exception e) { } finally { }\n"
        "    using (var u = f()) { }\n"
        "    lock (o) { }\n"
        "    do { } while (d);\n"
        "  }\n"
        "}\n"
    )
    assert brace_symbol_spans(src) == {"K": [1, 13], "K.M": [2, 12]}


def test_spans_csharp_braces_in_strings_and_comments_ignored():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "class S {\n"
        "  void M() {\n"
        "    var a = \"}\"; // }\n"
        "    /* } */\n"
        "    var b = @\"}\";\n"
        "  }\n"
        "}\n"
    )
    assert brace_symbol_spans(src) == {"S": [1, 7], "S.M": [2, 6]}


def test_spans_csharp_unclosed_braces_return_empty():
    from llt.brace_spans import brace_symbol_spans

    src = "public class Broken {\n  public void Open() {\n"
    assert brace_symbol_spans(src, "csharp") == {}


def test_spans_csharp_stray_closing_brace_returns_empty():
    from llt.brace_spans import brace_symbol_spans

    assert brace_symbol_spans("class A {\n}\n}\n", "csharp") == {}


# ------------------------------------------------------------- JS spans (R2)

def test_spans_web_function_and_class_method():
    from llt.brace_spans import brace_symbol_spans

    src = "class First {\n  one() { return 1; }\n}\nfunction freeFn() { return 2; }\n"
    assert brace_symbol_spans(src, "web") == {
        "First": [1, 3],
        "First.one": [2, 2],
        "freeFn": [4, 4],
    }


def test_spans_web_method_boundary_on_shared_lines():
    from llt.brace_spans import brace_symbol_spans

    src = "class Tiny { run() { return 1; }\n  tail() { return 2; } }\n"
    assert brace_symbol_spans(src, "web") == {"Tiny": [1, 2], "Tiny.tail": [2, 2]}


def test_spans_web_arrow_functions_const_let_var():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "const a = (x) => {\n"
        "  return x;\n"
        "};\n"
        "let b = () => { return 1; };\n"
        "var c = (p, q) => {\n"
        "  return p + q;\n"
        "};\n"
    )
    assert brace_symbol_spans(src, "web") == {"a": [1, 3], "b": [4, 4], "c": [5, 7]}


def test_spans_web_does_not_attach_bracket_lines_as_attributes():
    from llt.brace_spans import brace_symbol_spans

    src = "[Flags]\nclass TopAttr {\n  run() { return 1; }\n}\n"
    assert brace_symbol_spans(src, "web") == {"TopAttr": [2, 4], "TopAttr.run": [3, 3]}


def test_spans_web_member_bracket_line_not_attached():
    from llt.brace_spans import brace_symbol_spans

    src = "class C {\n  [x]\n  go() {\n  }\n}\n"
    assert brace_symbol_spans(src, "web") == {"C": [1, 5], "C.go": [3, 4]}


def test_spans_web_control_keywords_skipped_in_class_methods():
    from llt.brace_spans import brace_symbol_spans

    src = (
        "class K {\n"
        "  m() {\n"
        "    if (a) { x(); }\n"
        "    while (b) { }\n"
        "    switch (c) { }\n"
        "  }\n"
        "}\n"
    )
    assert brace_symbol_spans(src, "web") == {"K": [1, 7], "K.m": [2, 6]}


def test_spans_web_template_string_braces_ignored():
    from llt.brace_spans import brace_symbol_spans

    src = "function f() {\n  return `}{`;\n}\n"
    assert brace_symbol_spans(src, "web") == {"f": [1, 3]}


def test_spans_web_unclosed_braces_return_empty():
    from llt.brace_spans import brace_symbol_spans

    assert brace_symbol_spans("function f() {\n  return 1;\n", "web") == {}


def test_spans_web_stray_closing_brace_returns_empty():
    from llt.brace_spans import brace_symbol_spans

    assert brace_symbol_spans("function f() { }\n}\n", "web") == {}


def test_spans_web_empty_source_returns_empty_dict():
    from llt.brace_spans import brace_symbol_spans

    assert brace_symbol_spans("", "web") == {}
