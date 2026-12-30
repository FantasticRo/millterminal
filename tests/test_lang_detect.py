import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_extension_sets():
    from llt.lang_detect import CSHARP_EXTS, PYTHON_EXTS, SUPPORTED_EXTS, WEB_EXTS

    assert PYTHON_EXTS == frozenset({".py"})
    assert WEB_EXTS == frozenset({".js", ".mjs", ".html", ".css"})
    assert CSHARP_EXTS == frozenset({".cs"})
    assert SUPPORTED_EXTS == PYTHON_EXTS | WEB_EXTS | CSHARP_EXTS


def test_detect_profile_name_supported_languages():
    from llt.lang_detect import detect_profile_name

    assert detect_profile_name(["a.py", "tests/test_a.py"]) == "python"
    assert detect_profile_name([r"web\app.mjs", "web/style.css"]) == "web"
    assert detect_profile_name(["src/Calc.cs", "tests/CalcTests.cs"]) == "csharp"
    assert detect_profile_name(["src/A.CS"]) == "csharp"


def test_detect_profile_name_rejects_mixed_unsupported_or_empty_paths():
    from llt.lang_detect import detect_profile_name

    assert detect_profile_name(["a.py", "web/app.js"]) is None
    assert detect_profile_name(["app.csproj"]) is None
    assert detect_profile_name([]) is None
    assert detect_profile_name(["", "  "]) is None


def test_is_test_path_python_and_web():
    from llt.lang_detect import is_test_path

    assert is_test_path("tests/test_a.py", "python") is True
    assert is_test_path("a.py", "python") is False
    assert is_test_path("web/app.test.mjs", "web") is True
    assert is_test_path("web/app.spec.js", "web") is True
    assert is_test_path("web/test_app.js", "web") is True
    assert is_test_path("web/app.js", "web") is False


def test_is_test_path_csharp_and_unknown_profile():
    from llt.lang_detect import is_test_path

    assert is_test_path("tests/CalcTests.cs", "csharp") is True
    assert is_test_path("tests/CalcTest.cs", "csharp") is True
    assert is_test_path("Tests.cs", "csharp") is False
    assert is_test_path("src/Calc.cs", "csharp") is False
    assert is_test_path("a.py", "unknown") is False
