import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_check_html_structure():
    from llt.lang_web_parse import check_html_structure

    assert check_html_structure("<div><script>const x = 1;</script></div>") == []
    assert check_html_structure("<script>const x = 1;") == ["unclosed <script> tag"]
    assert check_html_structure("</style>") == ["unmatched </style> tag"]


def test_extract_inline_scripts():
    from llt.lang_web_parse import extract_inline_scripts

    assert extract_inline_scripts("<script>let a=1;</script><script>  </script>") == [
        "let a=1;"
    ]


def test_check_css_braces():
    from llt.lang_web_parse import check_css_braces

    assert check_css_braces("/* c */ .a { color: red; }") == []
    assert check_css_braces(".a { color: red;") == [
        "unclosed CSS brace(s): 1 remaining"
    ]
    assert check_css_braces("} .a {}") == ["unmatched closing brace '}' in CSS"]
    assert check_css_braces("/* only comment */") == ["CSS contains no rule blocks"]
    assert check_css_braces("/* unclosed") == ["unclosed CSS comment '/*'"]


def test_find_empty_js_functions():
    from llt.lang_web_parse import find_empty_js_functions

    assert find_empty_js_functions(
        "function f(x) {  } const g = () => {}; const h = () => { return 1; };"
    ) == ["function f(x) {  }", "=> {}"]


def test_parse_node_test_output():
    from llt.lang_web_parse import parse_node_test_output

    assert parse_node_test_output(
        "TAP version 13\n# tests 4\n# pass 3\n# fail 1\n# skipped 0\n"
        "    at Object.<anonymous> (web/math.test.mjs:12:5)\n"
    ) == {
        "collected": 4,
        "passed": 3,
        "failed": 1,
        "skipped": 0,
        "blamed": ["web/math.test.mjs"],
    }
    assert parse_node_test_output("no summary") == {
        "collected": 0,
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "blamed": [],
    }
