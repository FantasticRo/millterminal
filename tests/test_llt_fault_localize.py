"""Spec tests for llt.fault_localize.extract_failure_focus.

Contract: kanban/plans/llt-100x-builder/contracts.md, section fault_localize.
The module is imported inside each test so collection succeeds before it exists.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


EMPTY = {"tests": [], "locations": [], "assertions": [], "summary": "", "actionable": False}


# ---- Executable rules (one test per bullet) ----

def test_exec_opaque_crash_is_empty():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("opaque crash with no structured markers", "python")
    assert got == EMPTY


def test_exec_header_only_not_actionable():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("___ test_hang ___\nno assertion lines\n", "python")
    assert got == {
        "tests": ["test_hang"],
        "locations": [],
        "assertions": [],
        "summary": "Failing tests: test_hang",
        "actionable": False,
    }


def test_exec_python_full_example():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_fee ___\n"
        "tests\\test_fees.py:14: in test_fee\n"
        ">       assert calc(10) == 3\n"
        "E       AssertionError: assert 2 == 3\n"
        "=== short test summary info ===\n"
    )
    got = extract_failure_focus(detail, "python")
    assert got == {
        "tests": ["test_fee"],
        "locations": ["tests/test_fees.py:14"],
        "assertions": ["assert calc(10) == 3", "AssertionError: assert 2 == 3"],
        "summary": (
            "Failing tests: test_fee\n"
            "Locations: tests/test_fees.py:14\n"
            "Assertions:\n"
            "  - assert calc(10) == 3\n"
            "  - AssertionError: assert 2 == 3"
        ),
        "actionable": True,
    }


def test_exec_csharp_compiler_error():
    from llt.fault_localize import extract_failure_focus
    detail = "src\\Calc.cs(12,9): error CS0103: The name 'foo' does not exist in the current context\n"
    got = extract_failure_focus(detail, "csharp")
    assert got == {
        "tests": [],
        "locations": ["src/Calc.cs:12"],
        "assertions": ["CS0103: The name 'foo' does not exist in the current context"],
        "summary": (
            "Locations: src/Calc.cs:12\n"
            "Assertions:\n"
            "  - CS0103: The name 'foo' does not exist in the current context"
        ),
        "actionable": True,
    }


def test_exec_web_tap_actionable():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "not ok 1 - parses header # TODO check\n"
        "  AssertionError: bad\n"
        "  actual: 1\n"
        "  expected: 2\n"
        "  at x (src\\p.test.mjs:22:12)\n"
    )
    assert extract_failure_focus(detail, "web")["actionable"] is True


def test_exec_negative_cap_empties_summary():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("___ test_fee ___\n>   assert 1 == 2\n", "python", cap=-5)
    assert got["summary"] == ""


# ---- R1 hidden coverage ----

def test_r1_ignores_content_after_short_test_summary():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_a ___\n"
        "E   boom\n"
        "=== short test summary info ===\n"
        "E   after_summary_line\n"
        "pkg/mod.py:99: after\n"
    )
    got = extract_failure_focus(detail, "python")
    assert got["assertions"] == ["boom"]
    assert got["locations"] == []


def test_r1_split_on_failed_count_footer_and_warnings():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_a ___\n"
        "E   first\n"
        "=== warnings summary ===\n"
        "E   hidden_warning\n"
    )
    assert extract_failure_focus(detail, "python")["assertions"] == ["first"]
    detail2 = "___ test_a ___\nE   first\n=== 1 failed in 0.1s ===\nE   hidden\n"
    assert extract_failure_focus(detail2, "python")["assertions"] == ["first"]


def test_r1_crlf_normalized():
    from llt.fault_localize import extract_failure_focus
    detail = "___ test_a ___\r\nsrc\\m.py:3: in f\r\nE   bad\r\n"
    got = extract_failure_focus(detail, "python")
    assert got["tests"] == ["test_a"]
    assert got["locations"] == ["src/m.py:3"]
    assert got["assertions"] == ["bad"]


def test_r1_unique_test_headers():
    from llt.fault_localize import extract_failure_focus
    detail = "___ test_a ___\nE   x\n___ test_b ___\nE   y\n___ test_a ___\n"
    assert extract_failure_focus(detail, "python")["tests"] == ["test_a", "test_b"]


def test_r1_no_header_means_no_scan():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("E   bad\nsrc/m.py:3: in f\n", "python")
    assert got == EMPTY


def test_r1_blank_assertion_lines_skipped():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("___ test_a ___\nE   \nE   real\n", "python")
    assert got["assertions"] == ["real"]


def test_r1_windows_backslash_normalized():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("___ test_a ___\nsrc\\deep\\mod.py:7: in f\n", "python")
    assert got["locations"] == ["src/deep/mod.py:7"]


def test_r1_summary_top_five_tests_and_locations():
    from llt.fault_localize import extract_failure_focus
    lines = []
    for i in range(7):
        lines.append(f"___ test_{i} ___")
        lines.append(f"src/m{i}.py:{i + 1}: in f")
    got = extract_failure_focus("\n".join(lines) + "\n", "python")
    assert len(got["tests"]) == 7
    assert len(got["locations"]) == 7
    assert "Failing tests: test_0, test_1, test_2, test_3, test_4\n" in got["summary"] + "\n"
    assert "test_5" not in got["summary"]
    assert "Locations: src/m0.py:1, src/m1.py:2, src/m2.py:3, src/m3.py:4, src/m4.py:5" in got["summary"]
    assert "m5.py" not in got["summary"]


def test_r1_summary_top_eight_assertions():
    from llt.fault_localize import extract_failure_focus
    lines = ["___ test_a ___"] + [f"E   err{i}" for i in range(10)]
    got = extract_failure_focus("\n".join(lines) + "\n", "python")
    assert got["assertions"] == [f"err{i}" for i in range(10)]
    bullets = [ln for ln in got["summary"].splitlines() if ln.startswith("  - ")]
    assert bullets == [f"  - err{i}" for i in range(8)]
    assert "err8" not in got["summary"]


def test_r1_default_cap_is_1200():
    from llt.fault_localize import extract_failure_focus
    names = [str(i) + "a" * 300 for i in range(5)]
    detail = "".join(f"___ {n} ___\n" for n in names)
    got = extract_failure_focus(detail, "python")
    full = "Failing tests: " + ", ".join(names)
    assert len(full) > 1200
    assert got["summary"] == full[:1200]
    assert len(got["summary"]) == 1200


def test_r1_explicit_cap_truncates():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("___ test_hang ___\n", "python", cap=10)
    assert got["summary"] == "Failing tests: test_hang"[:10]


def test_r1_cap_zero_empty_summary():
    from llt.fault_localize import extract_failure_focus
    assert extract_failure_focus("___ test_a ___\n", "python", cap=0)["summary"] == ""


def test_r1_default_profile_is_python():
    from llt.fault_localize import extract_failure_focus
    detail = "___ test_a ___\nE   bad\n"
    assert extract_failure_focus(detail) == extract_failure_focus(detail, "python")
    assert extract_failure_focus(detail, None) == extract_failure_focus(detail, "python")


# ---- R2 hidden coverage ----

def test_r2_xunit_failed_test_and_assertions():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "  Failed Tests.CalcTests.Adds(x: 1) [5 ms]\n"
        "  Error Message:\n"
        "   Assert.Equal() Failure\n"
        "   Expected: 3\n"
        "   Actual:   2\n"
    )
    got = extract_failure_focus(detail, "csharp")
    assert got["tests"] == ["Tests.CalcTests.Adds(x: 1)"]
    assert got["assertions"] == ["Assert.Equal() Failure", "Expected: 3", "Actual:   2"]
    assert got["actionable"] is True
    assert got["summary"].startswith("Failing tests: Tests.CalcTests.Adds(x: 1)\n")


def test_r2_profile_case_insensitive():
    from llt.fault_localize import extract_failure_focus
    detail = "a.cs(3,1): error CS1002: ; expected\n"
    got = extract_failure_focus(detail, "CSharp")
    assert got["locations"] == ["a.cs:3"]
    assert got["assertions"] == ["CS1002: ; expected"]


def test_r2_csharp_markers_ignored_under_python_profile():
    from llt.fault_localize import extract_failure_focus
    detail = "a.cs(3,1): error CS1002: ; expected\n"
    assert extract_failure_focus(detail, "python") == EMPTY


def test_r2_multiple_compiler_errors_in_order():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "a.cs(3,1): error CS1002: one\n"
        "dir\\b.cs(8,2): error CS0103: two\n"
    )
    got = extract_failure_focus(detail, "csharp")
    assert got["locations"] == ["a.cs:3", "dir/b.cs:8"]
    assert got["assertions"] == ["CS1002: one", "CS0103: two"]


# ---- R3 hidden coverage ----

def test_r3_web_tap_full_extraction():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "not ok 1 - parses header # TODO check\n"
        "  AssertionError: bad\n"
        "  actual: 1\n"
        "  expected: 2\n"
        "  at x (src\\p.test.mjs:22:12)\n"
    )
    got = extract_failure_focus(detail, "web")
    assert got["tests"] == ["parses header"]
    assert got["locations"] == ["src/p.test.mjs:22"]
    assert got["assertions"] == ["AssertionError: bad", "actual: 1", "expected: 2"]
    assert got["summary"] == (
        "Failing tests: parses header\n"
        "Locations: src/p.test.mjs:22\n"
        "Assertions:\n"
        "  - AssertionError: bad\n"
        "  - actual: 1\n"
        "  - expected: 2"
    )


def test_r3_indented_not_ok_is_ignored():
    from llt.fault_localize import extract_failure_focus
    detail = "  not ok 1 - nested\n  AssertionError: bad\n"
    got = extract_failure_focus(detail, "web")
    assert got["tests"] == []
    assert got["actionable"] is False


def test_r3_actionable_false_when_assertions_absent():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("not ok 2 - lonely\n", "web")
    assert got["tests"] == ["lonely"]
    assert got["assertions"] == []
    assert got["actionable"] is False


def test_r3_actionable_false_when_tests_absent_for_web():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("AssertionError: bad\nat f (a.js:1:2)\n", "web")
    assert got["tests"] == []
    assert got["assertions"] == ["AssertionError: bad"]
    assert got["actionable"] is False


def test_r3_web_markers_ignored_under_python_profile():
    from llt.fault_localize import extract_failure_focus
    assert extract_failure_focus("not ok 1 - x\n  AssertionError: bad\n", "python") == EMPTY


def test_r3_python_actionable_requires_assertions():
    from llt.fault_localize import extract_failure_focus
    got = extract_failure_focus("___ test_a ___\nsrc/m.py:3: in f\n", "python")
    assert got["locations"] == ["src/m.py:3"]
    assert got["actionable"] is False


# ---- R1 test setup context (len(tests) <= 3) ----

def test_exec_setup_line_appended_to_summary():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_fee ___\n"
        "def test_fee():\n"
        "    state = {'x': 10}\n"
        ">   assert calc(state) == 3\n"
        "E   AssertionError: assert 2 == 3\n"
    )
    got = extract_failure_focus(detail, "python")
    assert got["summary"].endswith("Test setup:\n  state = {'x': 10}")


def test_r1_setup_excludes_def_and_decorator_lines():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_a ___\n"
        "    def helper():\n"
        "    @pytest.fixture\n"
        "    x = 1\n"
        "E   bad\n"
    )
    got = extract_failure_focus(detail, "python")
    assert got["summary"].endswith("Test setup:\n  x = 1")
    assert "def helper" not in got["summary"]
    assert "@pytest" not in got["summary"]


def test_r1_setup_requires_exactly_four_space_indent():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_a ___\n"
        "  two = 2\n"
        "        eight = 8\n"
        "no_indent = 0\n"
        "    four = 4\n"
        "E   bad\n"
    )
    got = extract_failure_focus(detail, "python")
    assert got["summary"].endswith("Test setup:\n  four = 4")
    assert "two = 2" not in got["summary"]
    assert "eight" not in got["summary"]
    assert "no_indent" not in got["summary"]


def test_r1_setup_lines_deduplicated_in_order():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_a ___\n"
        "    a = 1\n"
        "    b = 2\n"
        "    a = 1\n"
        "E   bad\n"
    )
    got = extract_failure_focus(detail, "python")
    assert got["summary"].endswith("Test setup:\n  a = 1\n  b = 2")


def test_r1_setup_capped_at_twelve_lines():
    from llt.fault_localize import extract_failure_focus
    body = "".join(f"    v{i} = {i}\n" for i in range(15))
    got = extract_failure_focus("___ test_a ___\n" + body + "E   bad\n", "python", cap=5000)
    setup = got["summary"].split("Test setup:\n", 1)[1].splitlines()
    assert setup == [f"  v{i} = {i}" for i in range(12)]
    assert "v12" not in got["summary"]


def test_r1_setup_included_for_three_tests():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_a ___\n    x = 1\n"
        "___ test_b ___\n"
        "___ test_c ___\n"
        "E   bad\n"
    )
    got = extract_failure_focus(detail, "python")
    assert len(got["tests"]) == 3
    assert "Test setup:\n  x = 1" in got["summary"]


def test_r1_setup_omitted_for_four_or_more_tests():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_a ___\n    x = 1\n"
        "___ test_b ___\n"
        "___ test_c ___\n"
        "___ test_d ___\n"
        "E   bad\n"
    )
    got = extract_failure_focus(detail, "python")
    assert len(got["tests"]) == 4
    assert "Test setup" not in got["summary"]
    assert "x = 1" not in got["summary"]


def test_r1_setup_ignored_after_summary_split():
    from llt.fault_localize import extract_failure_focus
    detail = (
        "___ test_a ___\n"
        "E   bad\n"
        "=== short test summary info ===\n"
        "    late = 1\n"
    )
    assert "Test setup" not in extract_failure_focus(detail, "python")["summary"]


def test_r1_setup_section_follows_assertions():
    from llt.fault_localize import extract_failure_focus
    detail = "___ test_a ___\n    x = 1\nE   bad\n"
    s = extract_failure_focus(detail, "python")["summary"]
    assert s.index("Assertions:") < s.index("Test setup:")


def test_r1_setup_not_collected_for_non_python_profiles():
    from llt.fault_localize import extract_failure_focus
    detail = "not ok 1 - t\n    x = 1\n  AssertionError: bad\n"
    assert "Test setup" not in extract_failure_focus(detail, "web")["summary"]
    detail2 = "a.cs(3,1): error CS1002: one\n    x = 1\n"
    assert "Test setup" not in extract_failure_focus(detail2, "csharp")["summary"]
