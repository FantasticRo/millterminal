import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", True),
        ("   \n\t  ", True),
        ("<complete file source>", True),
        ("  <complete module source>\n", True),
        ("<complete test source>", True),
        ("<complete source for src/app.js>", True),
        ("<COMPLETE FILE SOURCE>", True),
        ("<complete note>", False),
        ("<div>source</div>", False),
        ("<complete " + ("x" * 130) + " source>", False),
        ("<complete file source>\nx = 1", False),
    ],
)
def test_placeholder_executable_rules(body, expected):
    from llt.parse_clean import is_placeholder_body

    assert is_placeholder_body(body) is expected


def test_r1_rejects_more_than_120_chars_after_source():
    from llt.parse_clean import is_placeholder_body

    assert is_placeholder_body("<complete source " + ("y" * 130) + ">") is False


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<complete file source>", ""),
        ("```python\n<complete module source>\n```", ""),
        ("", ""),
        ("   \n  ", ""),
        ("x = 1\n</arg_value>", "x = 1\n"),
        ("x = 1\n  </tool_call>  \n", "x = 1\n"),
        ("x = 1\n</arg_value>\n<|eot_id|>", "x = 1\n"),
        ("x = 1<|end_of_text|>", "x = 1\n"),
        ("```javascript\nconst a = 1;\n</arg_value>\n```", "const a = 1;\n"),
        ("\n\ndef f():\n    return 2\n\n", "def f():\n    return 2\n"),
        (
            "const s = '</arg_value>';\nreturn s;",
            "const s = '</arg_value>';\nreturn s;\n",
        ),
    ],
)
def test_clean_executable_rules(body, expected):
    from llt.parse_clean import clean_section_body

    assert clean_section_body(body) == expected


def test_r2_peels_at_most_one_outer_fence():
    from llt.parse_clean import clean_section_body

    assert clean_section_body("```text\n```python\nx = 1\n```\n```\n") == (
        "```python\nx = 1\n```\n"
    )


def test_r3_strips_repeated_mixed_tags_with_crlf_and_spacing():
    from llt.parse_clean import clean_section_body

    assert clean_section_body(
        "x = 1\r\n  </arg_value>  \r\n</tool_call>\r\n<|eot_id|>\r\n"
    ) == "x = 1\n"


def test_r4_normalizes_nonplaceholder_without_adding_extra_newlines():
    from llt.parse_clean import clean_section_body

    assert clean_section_body("\nalpha\n\n") == "alpha\n"


def test_parse_files_ignores_placeholder_echo_in_favor_of_real_section():
    from llt.stages import parse_files

    reply = """=== FILE: src/app.py ===
<complete file source>
=== FILE: src/real.py ===
x = 1
</arg_value>
"""
    assert parse_files(reply) == {"src/real.py": "x = 1\n"}


def test_parse_files_placeholder_only_returns_empty():
    from llt.stages import parse_files

    assert parse_files("=== FILE: src/app.py ===\n<complete file source>\n") == {}


def test_parse_files_merges_named_fence_missing_from_delimited_reply():
    from llt.stages import parse_files

    reply = """=== FILE: src/app.js ===
export const value = 1;
</tool_call>
```javascript
// src/app.test.js
import { value } from './app.js';
const answer = value;
<|eot_id|>
```
"""
    assert parse_files(reply, expect=("src/app.js", "src/app.test.js")) == {
        "src/app.js": "export const value = 1;\n",
        "src/app.test.js": "import { value } from './app.js';\nconst answer = value;\n",
    }
