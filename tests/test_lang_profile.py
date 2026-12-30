"""Tests for the LLT language-profile seam."""

from dataclasses import FrozenInstanceError
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.lang import (  # noqa: E402
    PROFILES,
    PYTHON_PROFILE,
    LangProfile,
    detect_profile,
    get_profile,
    register_profile,
)
from llt.lang_detect import PYTHON_EXTS  # noqa: E402
from llt.sandbox import Project  # noqa: E402


def test_python_profile_defaults_are_frozen():
    assert PYTHON_PROFILE.name == "python"
    assert PYTHON_PROFILE.extensions == PYTHON_EXTS
    assert PYTHON_PROFILE.snapshot_patterns == ("**/*.py",)
    assert PYTHON_PROFILE.structural_checks == ()
    assert PYTHON_PROFILE.run_tests is None
    assert PYTHON_PROFILE.parse_blames is None
    assert PYTHON_PROFILE.prompt_fragments == ()
    assert PYTHON_PROFILE.is_test_file("pkg/test_mod.py")
    assert PROFILES["python"] is PYTHON_PROFILE

    with pytest.raises(FrozenInstanceError):
        PYTHON_PROFILE.name = "changed"  # type: ignore[misc]


def test_registry_and_detection():
    marker = LangProfile(
        name="marker",
        extensions=frozenset({".marker"}),
        snapshot_patterns=("**/*.marker",),
        is_test_file=lambda rel: rel.endswith(".test.marker"),
        structural_checks=(),
        run_tests=None,
        parse_blames=None,
        prompt_fragments=(),
    )
    register_profile(marker)
    assert get_profile("marker") is marker
    assert detect_profile(["a.py", "tests/test_a.py"]) is PYTHON_PROFILE
    assert detect_profile(["a.py", "web/app.js"]) is None

    del PROFILES["marker"]


def test_project_uses_profile_for_snapshot_and_test_discovery(tmp_path):
    web = LangProfile(
        name="web-custom",
        extensions=frozenset({".js", ".css"}),
        snapshot_patterns=("**/*.js", "**/*.css"),
        is_test_file=lambda rel: rel.endswith((".test.js", ".spec.js")),
        structural_checks=(),
        run_tests=None,
        parse_blames=None,
        prompt_fragments=(),
    )
    project = Project(
        "web",
        root=tmp_path,
        direct=True,
        allow_globs=["app.js", "style.css", "ignored.py", "app.test.js"],
        profile=web,
    )
    project.write("app.js", "console.log('app')")
    project.write("style.css", "body {}")
    project.write("ignored.py", "PYTHON_SENTINEL = True")
    project.write("app.test.js", "test('app', () => {})")

    assert project.profile is web
    assert project.card_test_files() == ["app.test.js"]
    snapshot = project.snapshot()
    assert "console.log('app')" in snapshot
    assert "body {}" in snapshot
    assert "PYTHON_SENTINEL" not in snapshot

    explicit = project.snapshot(pattern="**/*.py")
    assert "PYTHON_SENTINEL" in explicit
    assert "console.log('app')" not in explicit


def test_project_defaults_to_python_profile(tmp_path):
    project = Project("python", root=tmp_path, direct=True)
    assert project.profile is PYTHON_PROFILE
