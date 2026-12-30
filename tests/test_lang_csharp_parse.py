import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_check_csharp_structure_accepts_complete_code():
    from llt.lang_csharp_parse import check_csharp_structure

    assert check_csharp_structure("class A { int F() { return 1; } }") == []


def test_check_csharp_structure_rejects_not_implemented_stub():
    from llt.lang_csharp_parse import check_csharp_structure

    source = "class A { int F() { throw new NotImplementedException(); } }"

    assert check_csharp_structure(source) == [
        "NotImplementedException stub found in C# source"
    ]
    assert check_csharp_structure(source, allow_not_implemented=True) == []


def test_check_csharp_structure_rejects_placeholder_comments():
    from llt.lang_csharp_parse import check_csharp_structure

    assert check_csharp_structure(
        "class A { // TODO fix\n int F() { return 1; } }"
    ) == ["placeholder comment (TODO/FIXME/PLACEHOLDER) found in C# source"]


def test_check_csharp_structure_checks_braces():
    from llt.lang_csharp_parse import check_csharp_structure

    assert check_csharp_structure("class A { int F() { return 1; }") == [
        "unclosed C# brace(s): 1 remaining"
    ]
    assert check_csharp_structure("class A { } }") == [
        "unmatched closing brace '}' in C# source"
    ]


def test_csharp_lex_r1_comments_and_newline_preservation():
    from llt.lang_csharp_parse import _scan_csharp, check_csharp_structure

    assert check_csharp_structure("public class C { int x = 4 / 2; }") == []
    assert check_csharp_structure("/* unclosed { in comment */ public class C { }") == []
    assert check_csharp_structure("/* unclosed comment {") == []
    assert check_csharp_structure("/* TODO: stub */ public class C { }") == [
        "placeholder comment (TODO/FIXME/PLACEHOLDER) found in C# source"
    ]
    assert check_csharp_structure("class A { // FIXME later\n int F() { return 1; } }") == [
        "placeholder comment (TODO/FIXME/PLACEHOLDER) found in C# source"
    ]

    code, comments, extracted = _scan_csharp("/* line1\nline2 */\n// line3")
    assert code.count("\n") == 2
    assert comments == " line1\nline2 \n line3"
    assert extracted == [" line1\nline2 ", " line3"]


def test_csharp_lex_r2_char_and_regular_string_literals():
    from llt.lang_csharp_parse import check_csharp_structure

    assert check_csharp_structure("public class C { public char Q() => '\"'; }") == []
    assert check_csharp_structure("public class C { public char B() => '{'; }") == []
    assert check_csharp_structure("public class C { public char E() => '\\''; }") == []
    assert check_csharp_structure(r"public class C { public char S() => '\\'; }") == []
    assert check_csharp_structure('public class C { string a = "}"; }') == []


def test_csharp_lex_r3_verbatim_interpolated_and_raw_strings():
    from llt.lang_csharp_parse import check_csharp_structure

    assert check_csharp_structure(
        r'public class C { string a = @"C:\temp\"; string b = "{"; }'
    ) == []
    assert check_csharp_structure(
        'public class C { string a = @"say ""{"" ok"; }'
    ) == []
    assert check_csharp_structure('public class C { string a = $@"val={1} and {{"; }') == []
    assert check_csharp_structure('public class C { string a = @$"val={1} and }}"; }') == []
    assert check_csharp_structure('public class C { string a = $"val=\\"{1}\\" {{"; }') == []
    assert check_csharp_structure('public class C { string a = $"bad {"; }') == [
        "unclosed C# brace(s): 1 remaining"
    ]
    assert check_csharp_structure('public class C { string a = """\n{\n"""; }') == []
    assert check_csharp_structure('public class C { string a = """"\n"""\n{\n""""; }') == []
    assert check_csharp_structure('public class C { string a = $"{{ {1} }}"; }') == []


def test_csharp_lex_r4_stub_detection_and_brace_balance():
    from llt.lang_csharp_parse import check_csharp_structure

    assert check_csharp_structure(
        "class A { int F() { throw new NotImplementedException(); } }"
    ) == ["NotImplementedException stub found in C# source"]
    assert check_csharp_structure(
        "class A { int F() { throw new NotImplementedException(); } }",
        allow_not_implemented=True,
    ) == []
    assert check_csharp_structure(
        "class A { int F() { throw new System.NotImplementedException(); } }"
    ) == ["NotImplementedException stub found in C# source"]
    assert check_csharp_structure("class A { } }") == [
        "unmatched closing brace '}' in C# source"
    ]
    assert check_csharp_structure("class A { int F() { return 1; }") == [
        "unclosed C# brace(s): 1 remaining"
    ]


def test_parse_dotnet_diagnostics_keeps_errors_only():
    from llt.lang_csharp_parse import parse_dotnet_diagnostics

    assert parse_dotnet_diagnostics(
        "src\\Calc.cs(14,9): error CS0103: The name 'foo' does not exist "
        "[C:\\p\\App.csproj]\n"
        "src\\Calc.cs(20,1): warning CS0168: unused [C:\\p\\App.csproj]\n"
    ) == [
        {
            "file": "src/Calc.cs",
            "line": 14,
            "col": 9,
            "code": "CS0103",
            "msg": "The name 'foo' does not exist",
        }
    ]


def test_parse_dotnet_test_output():
    from llt.lang_csharp_parse import parse_dotnet_test_output

    assert parse_dotnet_test_output(
        "Passed!  - Failed:     0, Passed:     5, Skipped:     1, "
        "Total:     6, Duration: 12 ms\n"
    ) == {"collected": 6, "passed": 5, "failed": 0, "skipped": 1}
    assert parse_dotnet_test_output("no summary") == {
        "collected": 0,
        "passed": 0,
        "failed": 0,
        "skipped": 0,
    }
