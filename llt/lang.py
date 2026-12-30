"""Language profiles used by LocalMill."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .lang_detect import PYTHON_EXTS, detect_profile_name


@dataclass(frozen=True)
class LangProfile:
    """Capabilities and conventions for one supported language family."""

    name: str
    extensions: frozenset[str]
    snapshot_patterns: tuple[str, ...]
    is_test_file: Callable[[str], bool]
    structural_checks: tuple[Callable[..., Any], ...]
    run_tests: Callable[..., Any] | None
    parse_blames: Callable[..., Any] | None
    prompt_fragments: tuple[str, ...]


def _is_python_test_file(rel: str) -> bool:
    normalized = str(rel).replace("\\", "/").lstrip("./")
    name = normalized.rsplit("/", 1)[-1]
    return normalized.startswith("tests/") or name.startswith("test_")


PYTHON_PROFILE = LangProfile(
    name="python",
    extensions=PYTHON_EXTS,
    snapshot_patterns=("**/*.py",),
    is_test_file=_is_python_test_file,
    structural_checks=(),
    run_tests=None,
    parse_blames=None,
    prompt_fragments=(),
)

PROFILES: dict[str, LangProfile] = {"python": PYTHON_PROFILE}


def register_profile(profile: LangProfile) -> None:
    """Register or replace a language profile by name."""
    PROFILES[profile.name] = profile


def _ensure_builtin_profiles() -> None:
    """Load the built-in non-Python profiles without creating eager imports."""
    if "web" not in PROFILES:
        from . import lang_web  # noqa: F401
    if "csharp" not in PROFILES:
        from . import lang_csharp  # noqa: F401


def __getattr__(name: str) -> Any:
    """Expose built-in profiles lazily for backwards compatibility."""
    if name == "WEB_PROFILE":
        _ensure_builtin_profiles()
        return PROFILES["web"]
    if name == "CSHARP_PROFILE":
        _ensure_builtin_profiles()
        return PROFILES["csharp"]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_profile(name: str) -> LangProfile:
    """Return the registered profile named *name*."""
    _ensure_builtin_profiles()
    return PROFILES[name]


def detect_profile(paths: Sequence[str]) -> LangProfile | None:
    """Return the registered profile for the sole language family in *paths*."""
    _ensure_builtin_profiles()
    name = detect_profile_name(paths)
    return PROFILES.get(name) if name is not None else None
