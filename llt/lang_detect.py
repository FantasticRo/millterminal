"""Pure language-profile and test-path detection helpers."""

from pathlib import PurePosixPath
from typing import Sequence


PYTHON_EXTS = frozenset({".py"})
WEB_EXTS = frozenset({".js", ".mjs", ".html", ".css"})
CSHARP_EXTS = frozenset({".cs"})
SUPPORTED_EXTS = PYTHON_EXTS | WEB_EXTS | CSHARP_EXTS


def _normalized_path(path: str) -> PurePosixPath:
    return PurePosixPath(path.strip().replace("\\", "/"))


def detect_profile_name(paths: Sequence[str]) -> str | None:
    """Return the sole supported language family represented by *paths*."""
    families: set[str] = set()
    for raw_path in paths:
        path = _normalized_path(raw_path)
        if not str(path) or str(path) == ".":
            continue

        suffix = path.suffix.lower()
        if suffix in PYTHON_EXTS:
            families.add("python")
        elif suffix in WEB_EXTS:
            families.add("web")
        elif suffix in CSHARP_EXTS:
            families.add("csharp")
        else:
            return None

    if len(families) == 1:
        return families.pop()
    return None


def is_test_path(rel: str, profile_name: str = "python") -> bool:
    """Return whether *rel* has a test-file basename for *profile_name*."""
    path = _normalized_path(rel)
    name = path.name
    low = name.lower()

    if profile_name == "python":
        return name.startswith("test_") and low.endswith(".py")
    if profile_name == "web":
        return low.endswith((".test.js", ".test.mjs", ".spec.js", ".spec.mjs")) or (
            low.startswith("test_") and low.endswith((".js", ".mjs"))
        )
    if profile_name == "csharp":
        return low.endswith(("tests.cs", "test.cs")) and low not in ("tests.cs", "test.cs")
    return False
