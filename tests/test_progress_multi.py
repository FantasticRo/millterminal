import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


_EMPTY_SCORE = {"passed": 0, "failed": 0, "errors": 0, "failing": []}


def test_parse_dotnet_score_dict_empty():
    from llt.progress_multi import parse_dotnet_score_dict

    assert parse_dotnet_score_dict("") == _EMPTY_SCORE


def test_parse_dotnet_score_dict_passing_summary():
    from llt.progress_multi import parse_dotnet_score_dict

    detail = (
        "Passed!  - Failed:     0, Passed:    14, Skipped:     1, "
        "Total:    15, Duration: 100 ms"
    )

    assert parse_dotnet_score_dict(detail) == {
        "passed": 14,
        "failed": 0,
        "errors": 0,
        "failing": [],
    }


def test_parse_dotnet_score_dict_uses_last_summary_and_unique_sorted_failures():
    from llt.progress_multi import parse_dotnet_score_dict

    detail = (
        "  Failed CalcTests.SubTest [4 ms]\n"
        "  Failed CalcTests.AddTest(x: 1) [2 ms]\n"
        "  Failed CalcTests.SubTest [4 ms]\n"
        "Passed!  - Failed: 0, Passed: 2, Skipped: 0, Total: 2\n"
        "Failed!  - Failed:     2, Passed:     5, Skipped:     0, Total:     7, "
        "Duration: 12 ms\n"
    )

    assert parse_dotnet_score_dict(detail) == {
        "passed": 5,
        "failed": 2,
        "errors": 0,
        "failing": ["CalcTests.AddTest(x: 1)", "CalcTests.SubTest"],
    }


def test_parse_dotnet_score_dict_xunit_failure_line():
    from llt.progress_multi import parse_dotnet_score_dict

    detail = (
        "[xUnit.net 00:00.12]     Sample.UnitTests.ZoomTests.ClampTest [FAIL]\n"
        "Failed! - Failed: 1, Passed: 3, Skipped: 0, Total: 4\n"
    )

    assert parse_dotnet_score_dict(detail) == {
        "passed": 3,
        "failed": 1,
        "errors": 0,
        "failing": ["Sample.UnitTests.ZoomTests.ClampTest"],
    }


def test_parse_dotnet_score_dict_hidden_r1_case_insensitive_and_none_input():
    from llt.progress_multi import parse_dotnet_score_dict

    assert parse_dotnet_score_dict(None) == _EMPTY_SCORE
    assert parse_dotnet_score_dict(
        "pAsSeD! - fAiLeD: 7, pAsSeD: 11, sKiPpEd: 3, tOtAl: 21"
    ) == {"passed": 11, "failed": 7, "errors": 0, "failing": []}


def test_parse_dotnet_score_dict_hidden_r2_exact_line_shapes_only():
    from llt.progress_multi import parse_dotnet_score_dict

    detail = (
        "Failed Example.Valid_Name.Test42 [FAIL]\n"
        "prefix Failed Example.Prefixed [FAIL]\n"
        "Failed 9Invalid [FAIL]\n"
        "Failed Example.Trailing junk\n"
        "[xUnit.net 00:00.01] Example.Xunit_Name [runner note]\n"
    )

    assert parse_dotnet_score_dict(detail) == {
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "failing": ["Example.Valid_Name.Test42", "Example.Xunit_Name"],
    }


def test_parse_node_score_dict_empty():
    from llt.progress_multi import parse_node_score_dict

    assert parse_node_score_dict("") == _EMPTY_SCORE


def test_parse_node_score_dict_tap_summary_and_top_level_failures():
    from llt.progress_multi import parse_node_score_dict

    detail = (
        "TAP version 13\n"
        "ok 1 - routingKey basic\n"
        "not ok 2 - splitSectionHeading edge\n"
        "  not ok 99 - indented nested diagnostic ignored\n"
        "not ok 3 - alpha test # TODO reason\n"
        "not ok 2 - splitSectionHeading edge\n"
        "# tests 4\n"
        "# pass 2\n"
        "# fail 2\n"
        "# skipped 0\n"
    )

    assert parse_node_score_dict(detail) == {
        "passed": 2,
        "failed": 2,
        "errors": 0,
        "failing": ["alpha test", "splitSectionHeading edge"],
    }


def test_parse_node_score_dict_hidden_r3_last_per_key_none_and_directive_spacing():
    from llt.progress_multi import parse_node_score_dict

    assert parse_node_score_dict(None) == _EMPTY_SCORE
    detail = (
        "# pass 1\n"
        "# fail 4\n"
        "not ok 8 - second pass # SKIP reason\n"
        "# pass 3\n"
        "# fail 2\n"
        "not ok 9 - first-pass\t# TODO later\n"
    )

    assert parse_node_score_dict(detail) == {
        "passed": 3,
        "failed": 2,
        "errors": 0,
        "failing": ["first-pass", "second pass"],
    }
