"""A blocked chunk must not delete the verified work of chunks that already sealed.

project-i trial, 2026-11-15: in repo mode every chunk of a card tends
to write the same module (and every chunk owns all of the card's test files), so
when one chunk blocked, reverting "its" files put the module back to its pre-run
bytes and threw away every sealed chunk in it. 40 of 82 "nothing was built"
attempts had at least one sealed chunk discarded that way
(project-b/t58: 4 of 7 sealed, nothing kept).
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.engine import Engine  # noqa: E402
from llt.sandbox import Project  # noqa: E402

MOD = "pkg/plan.py"
TEST = "pkg/test_plan.py"


def _repo_project(tmp_path, quarantine_enabled=False):
    (tmp_path / "pkg").mkdir()
    (tmp_path / MOD).write_text("ORIGINAL = 1\n", encoding="utf-8")
    return Project("p", root=tmp_path, direct=True, allow_globs=[MOD, TEST],
                   quarantine_enabled=quarantine_enabled)


def _clear(project, module):
    return Engine._clear_chunk_files(SimpleNamespace(project=project), module)


def test_a_blocked_chunk_restores_a_shared_file_to_its_sealed_bytes(tmp_path):
    p = _repo_project(tmp_path)
    p.write(MOD, "def sealed_part():\n    return 1\n")
    p.mark_sealed(p.chunk_files(MOD))                     # chunk 1 sealed
    p.write(MOD, "def sealed_part():\n    return 1\n\ndef broken(:\n")  # chunk 2 fails

    moved, kept = _clear(p, MOD)

    assert MOD in kept
    assert MOD not in moved
    assert p.read(MOD) == "def sealed_part():\n    return 1\n"


def test_without_a_seal_the_old_revert_still_applies(tmp_path):
    """The load-bearing negative: nothing sealed means pre-run bytes, as before."""
    p = _repo_project(tmp_path)
    p.write(MOD, "def broken(:\n")

    moved, kept = _clear(p, MOD)

    assert kept == []
    assert MOD in moved
    assert p.read(MOD) == "ORIGINAL = 1\n"


def test_a_file_written_by_a_sealed_chunk_comes_back(tmp_path):
    p = _repo_project(tmp_path)
    p.write(TEST, "def test_a():\n    assert True\n")
    p.mark_sealed([TEST])
    p.write(TEST, "garbage(\n")

    assert p.restore_sealed([TEST]) == [TEST]
    assert p.read(TEST) == "def test_a():\n    assert True\n"


def test_a_file_absent_at_the_seal_is_removed_again(tmp_path):
    p = _repo_project(tmp_path)
    p.mark_sealed([TEST])                                 # TEST did not exist yet
    p.write(TEST, "garbage(\n")

    assert p.restore_sealed([TEST]) == [TEST]
    assert not (tmp_path / TEST).exists()


def test_out_of_scope_paths_are_never_recorded(tmp_path):
    p = _repo_project(tmp_path)
    p.mark_sealed(["elsewhere/x.py"])
    assert not p.is_sealed("elsewhere/x.py")


def test_the_latest_seal_wins(tmp_path):
    p = _repo_project(tmp_path)
    p.write(MOD, "A = 1\n")
    p.mark_sealed([MOD])
    p.write(MOD, "A = 1\nB = 2\n")
    p.mark_sealed([MOD])                                  # a second chunk sealed
    p.write(MOD, "broken(\n")

    _clear(p, MOD)

    assert p.read(MOD) == "A = 1\nB = 2\n"


def test_native_quarantine_mode_also_keeps_sealed_work(tmp_path):
    p = Project("p", root=tmp_path / "ws", direct=True)   # quarantine_enabled
    p.write("thing.py", "GOOD = 1\n")
    p.mark_sealed(p.chunk_files("thing.py"))
    p.write("thing.py", "broken(\n")

    moved, kept = _clear(p, "thing.py")

    assert "thing.py" in kept
    assert p.read("thing.py") == "GOOD = 1\n"
