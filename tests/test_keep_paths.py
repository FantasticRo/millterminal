#!/usr/bin/env python3
"""`run_plan(keep_paths=...)` -- two callers that want opposite things.

REGRESSION, `project-c/t17` on 2026-09-08. The kanban `builder:
local` adapter drives this engine against a REAL repository, where a chunk's
`module` must be the repo-relative path named in the card's `touch:` globs. The
plan stage was reducing every path to a lowercase basename and suffixing
duplicates with `_2`/`_3` -- correct for LLT's own greenfield workspace, fatal
in-repo. `kanban/kanban_db.py` became `kanban_db.py`, the three chunks that also
edited it became `kanban_db_2.py`, `kanban_db_3.py`, `kanban_db_4.py`, and the
sandbox refused every single write:

    refused write: path 'kanban_db.py' is outside this card's touch:
    kanban/kanban_db.py, kanban/test_observations_db.py

The run burned 570s of GPU time and sealed nothing. Fixing the plan PROMPT was
not enough -- the rewrite happens in code, after the model's reply is parsed, so
it overrode whatever the model said.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llt import stages  # noqa: E402
from llt.config import Contract  # noqa: E402


_T17_PLAN = [
    {"name": "add_observations_table", "module": "kanban/kanban_db.py",
     "spec": "s", "acceptance": "a"},
    {"name": "add_observation_event_kind", "module": "kanban/kanban_db.py",
     "spec": "s", "acceptance": "a"},
    {"name": "add_found_on_to_tasks", "module": "kanban/kanban_db.py",
     "spec": "s", "acceptance": "a"},
    {"name": "test_observations_table", "module": "kanban/test_observations_db.py",
     "spec": "s", "acceptance": "a"},
]


@pytest.fixture()
def planning(monkeypatch):
    def _install(plan):
        monkeypatch.setattr(
            stages, "call",
            lambda *a, **k: stages.LLMResult(
                text=json.dumps(plan), seconds=1.0, model="fake", role="extract"),
        )
    return _install


def _run(keep_paths):
    spec = stages.StageSpec(name="plan", model="fake", role="extract")
    return stages.run_plan(spec, "goal", None, Contract(), False, 12, None,
                           keep_paths)


def test_in_repo_mode_preserves_the_planned_path(planning):
    planning(_T17_PLAN)
    r = _run(keep_paths=True)
    assert r.ok
    assert [c["module"] for c in r.payload] == [
        "kanban/kanban_db.py", "kanban/kanban_db.py", "kanban/kanban_db.py",
        "kanban/test_observations_db.py",
    ]


def test_in_repo_mode_invents_no_variant_filenames(planning):
    """The exact failure: three chunks editing one existing file must stay
    pointed at that file, not at files that do not exist."""
    planning(_T17_PLAN)
    r = _run(keep_paths=True)
    modules = [c["module"] for c in r.payload]
    assert not any("_2" in m or "_3" in m or "_4" in m for m in modules)
    assert len(set(modules)) == 2


def test_native_mode_still_flattens_and_uniquifies(planning):
    """LLT's own greenfield behaviour is unchanged -- it generates fresh files
    into a flat workspace, where two chunks sharing a name would overwrite each
    other. This is the default, and nothing outside kanban opts in."""
    planning(_T17_PLAN)
    r = _run(keep_paths=False)
    assert [c["module"] for c in r.payload] == [
        "kanban_db.py", "kanban_db_2.py", "kanban_db_3.py",
        "test_observations_db.py",
    ]


def test_keep_paths_defaults_to_native_behaviour(planning):
    """An existing caller that passes nothing keeps exactly what it had."""
    planning(_T17_PLAN)
    spec = stages.StageSpec(name="plan", model="fake", role="extract")
    r = stages.run_plan(spec, "goal", None, Contract(), False, 12, None)
    assert [c["module"] for c in r.payload][:2] == ["kanban_db.py",
                                                   "kanban_db_2.py"]


def test_in_repo_mode_still_appends_the_py_suffix(planning):
    planning([{"name": "n", "module": "kanban/thing", "spec": "s",
               "acceptance": "a"}])
    r = _run(keep_paths=True)
    assert r.payload[0]["module"] == "kanban/thing.py"


def test_in_repo_mode_normalises_windows_separators(planning):
    planning([{"name": "n", "module": "kanban" + chr(92) + "kanban_db.py",
               "spec": "s", "acceptance": "a"}])
    r = _run(keep_paths=True)
    assert r.payload[0]["module"] == "kanban/kanban_db.py"


def test_in_repo_mode_does_not_lowercase_a_real_path(planning):
    """Native mode lowercases; on a case-sensitive checkout that would rename
    the file out from under the card."""
    planning([{"name": "n", "module": "kanban/MixedCase.py", "spec": "s",
               "acceptance": "a"}])
    r = _run(keep_paths=True)
    assert r.payload[0]["module"] == "kanban/MixedCase.py"


# ==============================================================================
# in-repo build: the repo's own paths, never an invented one
# ==============================================================================
#
# A chunk writes its module together with the card's declared test file, or --
# when the card names no test file to pair with -- just its module. What it
# never does is invent a path. See the pairing section at the end of this file
# for why "one file per chunk" was the wrong correction.
#
# Second layer of the same regression. After the plan-stage fix above, t17's
# chunks finally carried correct paths -- and every write was STILL refused:
#
#     refused write: path 'tests/test_kanban_db.py' is outside this card's touch:
#     kanban/kanban_db.py, kanban/test_observations_db.py
#
# `run_build` hardcoded `tests/test_<stem>.py` alongside every module and then
# REQUIRED that a `tests/` file be written. Both are LLT's greenfield convention
# and neither can hold in a real repository.

from pathlib import Path  # noqa: E402

from llt.sandbox import Project  # noqa: E402


def _chunk(module, idx=1):
    return type("C", (), {"idx": idx, "module": module, "name": "n",
                          "spec": "s", "acceptance": "a"})()


def _project(tmp_path, allow_globs=()):
    return Project("p", root=tmp_path, direct=True, allow_globs=allow_globs,
                   quarantine_enabled=False)


@pytest.fixture()
def capture_build(monkeypatch):
    """Capture the build prompt and reply with whatever the test wants."""
    seen = {}

    def _install(reply):
        def fake_call(spec, prompt, **k):
            seen["prompt"] = prompt
            return stages.LLMResult(text=reply, seconds=1.0, model="fake",
                                    role="codegen")
        monkeypatch.setattr(stages, "call", fake_call)
        return seen
    return _install


def test_in_repo_build_asks_for_one_file_at_the_cards_path(tmp_path,
                                                           capture_build):
    seen = capture_build(
        "=== FILE: kanban/kanban_db.py ===\nVALUE = 1\n=== END ===")
    project = _project(tmp_path, allow_globs=["kanban/kanban_db.py"])
    spec = stages.StageSpec(name="build", model="fake", role="codegen")

    r = stages.run_build(spec, "goal", _chunk("kanban/kanban_db.py"), project)

    assert r.ok, r.detail
    assert r.files == ["kanban/kanban_db.py"]
    assert "tests/test_kanban_db.py" not in seen["prompt"]
    assert "WRITE EXACTLY ONE FILE" in seen["prompt"]


def test_in_repo_build_does_not_require_a_tests_directory_file(tmp_path,
                                                               capture_build):
    """The exact refusal that blocked t17 after its paths were already right."""
    capture_build("=== FILE: kanban/kanban_db.py ===\nVALUE = 1\n=== END ===")
    project = _project(tmp_path, allow_globs=["kanban/kanban_db.py"])
    spec = stages.StageSpec(name="build", model="fake", role="codegen")

    r = stages.run_build(spec, "goal", _chunk("kanban/kanban_db.py"), project)

    assert r.ok
    assert "no test file written" not in (r.detail or "")


def test_a_test_file_chunk_is_just_a_chunk_whose_module_is_the_test(
        tmp_path, capture_build):
    """The plan gives the test file its own chunks; it needs no companion."""
    capture_build("=== FILE: kanban/test_observations_db.py ===\n"
                  "def test_x():\n    assert True\n=== END ===")
    project = _project(tmp_path,
                       allow_globs=["kanban/test_observations_db.py"])
    spec = stages.StageSpec(name="build", model="fake", role="codegen")

    r = stages.run_build(spec, "goal",
                         _chunk("kanban/test_observations_db.py"), project)

    assert r.ok
    assert r.files == ["kanban/test_observations_db.py"]


def test_native_build_still_demands_the_module_and_its_test(tmp_path,
                                                            capture_build):
    """No allow_globs means LLT's own greenfield mode, unchanged: two files,
    and a build that writes only the module is rejected."""
    seen = capture_build("=== FILE: thing.py ===\nVALUE = 1\n=== END ===")
    project = _project(tmp_path)                       # no allow_globs
    spec = stages.StageSpec(name="build", model="fake", role="codegen")

    r = stages.run_build(spec, "goal", _chunk("thing.py"), project)

    assert not r.ok
    assert "no test file written" in r.detail
    assert "tests/test_thing.py" in seen["prompt"]


def test_native_build_accepts_the_pair(tmp_path, capture_build):
    capture_build("=== FILE: thing.py ===\nVALUE = 1\n"
                  "=== FILE: tests/test_thing.py ===\n"
                  "def test_x():\n    assert True\n=== END ===")
    project = _project(tmp_path)
    spec = stages.StageSpec(name="build", model="fake", role="codegen")

    r = stages.run_build(spec, "goal", _chunk("thing.py"), project)

    assert r.ok
    assert set(r.files) == {"thing.py", "tests/test_thing.py"}


# ==============================================================================
# the audit: every place the flat-greenfield layout leaked into repo mode
# ==============================================================================
#
# Four of these were each found by burning a real run. The fifth through ninth
# were found by grepping for the assumption instead, on 2026-09-08.

def test_is_test_file_recognises_both_layouts():
    for rel in ("tests/test_x.py", "kanban/test_observations_db.py",
                "test_top_level.py", "a/b/test_deep.py"):
        assert stages.is_test_file(rel), rel
    for rel in ("kanban/kanban_db.py", "tests_helper.py", "x/testing.py",
                "contest.py"):
        assert not stages.is_test_file(rel), rel


def test_no_gate_uses_the_bare_tests_prefix_any_more():
    """The audit itself. Five gates skipped test files with a bare
    `rel.startswith("tests/")`, which in a repository skips nothing -- so the
    stub scan, the import check and the duplicate-definition map all silently
    began reading test files as modules. If a new one appears, this fails."""
    import re
    src = pathlib.Path(stages.__file__).read_text(encoding="utf-8")
    # Only real branches, so this cannot trip over prose that QUOTES the
    # old pattern -- including the note explaining why it was replaced.
    pattern = re.compile(
        r'^\s*(?:if|elif)\s+(?:not\s+)?rel\.startswith\("tests/"\)')
    offenders = [l for l in src.splitlines() if pattern.match(l)]
    assert not offenders, "bare tests/ prefix still used:\n" + "\n".join(offenders)


def test_a_chunk_in_repo_owns_only_its_own_file(tmp_path):
    """`owned` flows into `run_validate` -> pytest's target paths. The native
    pairing put a file nobody wrote on that list, and pytest exited 4."""
    p = Project("p", root=tmp_path, direct=True,
                allow_globs=["kanban/kanban_db.py"], quarantine_enabled=False)
    assert p.chunk_files("kanban/kanban_db.py") == ["kanban/kanban_db.py"]


def test_a_chunk_natively_still_owns_its_module_and_test(tmp_path):
    p = Project("p", root=tmp_path, direct=True, quarantine_enabled=False)
    assert p.chunk_files("thing.py") == ["thing.py", "tests/test_thing.py"]


# ==============================================================================
# in-repo pairing: a module and the card's REAL test file, validated together
# ==============================================================================
#
# Correcting an over-correction of my own. "One file per chunk" fixed the
# invented `tests/test_<stem>.py` path but broke validation outright: a module
# chunk then owned only itself, `run_validate` runs pytest over what a chunk
# owns, and a module collects no tests -- so every module chunk failed with
# "pytest collected no tests" and could never pass.
#
# LLT's native pairing was right all along; only the PATH was wrong. The card
# already names its test file in `touch:`, so that is what gets paired.

_PAIR = ["kanban/observations.py", "kanban/test_observations_db.py"]


def test_card_test_files_reads_the_touch_globs(tmp_path):
    p = _project(tmp_path, allow_globs=_PAIR)
    assert p.card_test_files() == ["kanban/test_observations_db.py"]


def test_card_test_files_ignores_wildcards(tmp_path):
    p = _project(tmp_path, allow_globs=["kanban/*.py", "kanban/test_x.py"])
    assert p.card_test_files() == ["kanban/test_x.py"]


def test_a_module_chunk_owns_the_cards_test_file_so_it_can_be_validated(tmp_path):
    p = _project(tmp_path, allow_globs=_PAIR)
    assert p.chunk_files("kanban/observations.py") == _PAIR


def test_a_test_chunk_does_not_own_itself_twice(tmp_path):
    p = _project(tmp_path, allow_globs=_PAIR)
    assert p.chunk_files("kanban/test_observations_db.py") == \
        ["kanban/test_observations_db.py"]


def test_in_repo_build_asks_for_the_pair_at_the_cards_own_paths(tmp_path,
                                                                capture_build):
    """The whole point: two files, both at paths the card declared, neither
    invented."""
    seen = capture_build(
        "=== FILE: kanban/observations.py ===\nVALUE = 1\n"
        "=== FILE: kanban/test_observations_db.py ===\n"
        "def test_x():\n    assert True\n=== END ===")
    project = _project(tmp_path, allow_globs=_PAIR)
    spec = stages.StageSpec(name="build", model="fake", role="codegen")

    r = stages.run_build(spec, "goal", _chunk("kanban/observations.py"), project)

    assert r.ok, r.detail
    assert set(r.files) == set(_PAIR)
    assert "tests/test_observations.py" not in seen["prompt"]
    assert "kanban/test_observations_db.py" in seen["prompt"]


def test_a_card_with_no_test_file_still_writes_exactly_one(tmp_path,
                                                           capture_build):
    """t17's shape, where the only touch glob is a module: nothing to pair
    with, so the single-file prompt is correct."""
    seen = capture_build(
        "=== FILE: kanban/kanban_db.py ===\nVALUE = 1\n=== END ===")
    project = _project(tmp_path, allow_globs=["kanban/kanban_db.py"])
    spec = stages.StageSpec(name="build", model="fake", role="codegen")

    r = stages.run_build(spec, "goal", _chunk("kanban/kanban_db.py"), project)

    assert r.ok and r.files == ["kanban/kanban_db.py"]
    assert "WRITE EXACTLY ONE FILE" in seen["prompt"]


def test_a_build_that_skips_the_requested_test_file_is_rejected(tmp_path,
                                                                capture_build):
    capture_build("=== FILE: kanban/observations.py ===\nVALUE = 1\n=== END ===")
    project = _project(tmp_path, allow_globs=_PAIR)
    spec = stages.StageSpec(name="build", model="fake", role="codegen")

    r = stages.run_build(spec, "goal", _chunk("kanban/observations.py"), project)

    assert not r.ok
    assert "no test file written" in r.detail
