"""project-f/t44: a write hook so a caller can splice instead of replace.

`Project.write` always overwrote a file's whole body. Kanban's local build wants
to replace one function in a big file rather than rewrite it from scratch, so
`Project` gains an optional `write_transform` hook that gets a chance to turn
"new text for this path" into "the text that should actually land", given the
file's current content. A `ValueError` from the hook means "refuse this write",
surfaced the same way every other sandbox refusal is: as a `SandboxViolation`,
with the file left untouched.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.sandbox import Project, SandboxViolation  # noqa: E402


def test_write_transform_unset_behaves_like_today(tmp_path):
    project = Project("demo", root=tmp_path, direct=True)
    record = project.write("a.py", "x = 1")
    assert record.rel == "a.py"
    assert (project.root / "a.py").read_text(encoding="utf-8") == "x = 1\n"


def test_write_transform_receives_rel_content_and_original(tmp_path):
    project = Project("demo", root=tmp_path, direct=True)
    project.write("a.py", "x = 1")

    seen = {}

    def transform(rel_posix, content, original):
        seen["rel_posix"] = rel_posix
        seen["content"] = content
        seen["original"] = original
        return content

    project.write_transform = transform
    project.write("a.py", "x = 2")

    assert seen["rel_posix"] == "a.py"
    assert seen["content"] == "x = 2"
    assert seen["original"] == "x = 1\n"


def test_write_transform_sees_none_for_a_new_file(tmp_path):
    project = Project("demo", root=tmp_path, direct=True)
    seen = {}

    def transform(rel_posix, content, original):
        seen["original"] = original
        return content

    project.write_transform = transform
    project.write("new.py", "x = 1")

    assert seen["original"] is None


def test_write_transform_output_is_what_lands_on_disk(tmp_path):
    project = Project("demo", root=tmp_path, direct=True)
    project.write("a.py", "def f():\n    return 1\n")

    def transform(rel_posix, content, original):
        return (original or "") + content

    project.write_transform = transform
    project.write("a.py", "def g():\n    return 2\n")

    assert (project.root / "a.py").read_text(encoding="utf-8") == (
        "def f():\n    return 1\ndef g():\n    return 2\n"
    )


def test_write_transform_value_error_becomes_sandbox_violation(tmp_path):
    project = Project("demo", root=tmp_path, direct=True)
    project.write("a.py", "x = 1")

    def transform(rel_posix, content, original):
        raise ValueError("no such function to splice")

    project.write_transform = transform

    with pytest.raises(SandboxViolation, match="no such function to splice"):
        project.write("a.py", "x = 2")

    assert (project.root / "a.py").read_text(encoding="utf-8") == "x = 1\n"


def test_write_transform_refusal_leaves_a_new_file_unwritten(tmp_path):
    project = Project("demo", root=tmp_path, direct=True)

    def transform(rel_posix, content, original):
        raise ValueError("refused")

    project.write_transform = transform

    with pytest.raises(SandboxViolation, match="refused"):
        project.write("new.py", "x = 1")

    assert not (project.root / "new.py").exists()


def test_splice_targets_default_empty_and_stored(tmp_path):
    project = Project("demo", root=tmp_path, direct=True)
    assert project.splice_targets == {}

    targets = {"a.py": {"qualnames": ["f"], "context": "replace f"}}
    project2 = Project("demo2", root=tmp_path / "other", direct=True,
                        splice_targets=targets)
    assert project2.splice_targets == targets
