"""Guards in the auto-patch build path: no-diff patches and duplicate top-level defs."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.lang import PYTHON_PROFILE  # noqa: E402
from llt.sandbox import Project  # noqa: E402

MODULE = "pkg/mod.py"
SOURCE = (
    "def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n\n\n"
    "def gamma():\n    return 3\n\n\ndef delta():\n    return 4\n"
)


def _project(tmp_path):
    target = tmp_path / MODULE
    target.parent.mkdir(parents=True)
    target.write_text(SOURCE, encoding="utf-8")
    return Project("demo", root=tmp_path, direct=True, allow_globs=(MODULE,),
                   auto_patch_min_bytes=50, profile=PYTHON_PROFILE), target


def _run(project, monkeypatch, reply):
    def fake_call(spec, prompt, **kw):
        return stages.LLMResult(text=reply, role="codegen", model="m", seconds=0.1)

    monkeypatch.setattr(stages, "call", fake_call)
    chunk = SimpleNamespace(idx=1, name="c", spec="s", acceptance="a", module=MODULE)
    return stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal", chunk, project)


def test_duplicate_toplevel_def_is_reported():
    msg = stages._check_patched_syntax("def f():\n    return 1\nclass f:\n    pass\n", MODULE, "python")
    assert msg == f"patched {MODULE} has duplicate top-level definitions: f"


def test_unique_defs_pass_syntax_check():
    assert stages._check_patched_syntax(SOURCE, MODULE, "python") is None


def test_duplicate_def_patch_rejected_without_write(tmp_path, monkeypatch):
    project, target = _project(tmp_path)
    reply = (
        "<<<<<<< SEARCH\ndef delta():\n    return 4\n=======\n"
        "def delta():\n    return 4\n\n\ndef alpha():\n    return 9\n>>>>>>> REPLACE\n"
    )
    res = _run(project, monkeypatch, reply)
    assert not res.ok
    assert "duplicate top-level definitions: alpha" in res.detail
    assert target.read_text(encoding="utf-8") == SOURCE


def test_noop_patch_rejected_without_write(tmp_path, monkeypatch):
    project, target = _project(tmp_path)
    reply = (
        "<<<<<<< SEARCH\ndef beta():\n    return 2\n=======\n"
        "def beta():\n    return 2\n>>>>>>> REPLACE\n"
    )
    res = _run(project, monkeypatch, reply)
    assert not res.ok
    assert res.detail  # no-op blocks are rejected upstream or as "no change"
    assert target.read_text(encoding="utf-8") == SOURCE


def test_identical_whole_file_reply_reports_no_change(tmp_path, monkeypatch):
    project, target = _project(tmp_path)
    monkeypatch.setattr(stages, "parse_files", lambda text, expect=None: {MODULE: SOURCE})
    res = _run(project, monkeypatch, "irrelevant")
    assert not res.ok
    assert res.detail == f"patch produced no change to {MODULE}"
    assert target.read_text(encoding="utf-8") == SOURCE


def test_real_edit_still_applies(tmp_path, monkeypatch):
    project, target = _project(tmp_path)
    reply = (
        "<<<<<<< SEARCH\n    return 2\n=======\n    return 22\n>>>>>>> REPLACE\n"
    )
    res = _run(project, monkeypatch, reply)
    assert res.ok, res.detail
    assert "return 22" in target.read_text(encoding="utf-8")
