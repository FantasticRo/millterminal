"""A spec test the card verifies against is collected by pytest but never written.

project-b/t03 (2026-10-19): listing it in card_test_files made the builder
write it, and the jail refused the write on every attempt.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.sandbox import Project


def test_verify_test_is_not_a_write_target(tmp_path):
    p = Project("x", root=tmp_path, direct=True,
                allow_globs=["pkg/mod.py"],
                verify_tests=["pkg/tests/test_mod.py"])
    assert p.card_test_files() == []
    assert p.read_only_tests() == ["pkg/tests/test_mod.py"]
    assert p.chunk_files("pkg/mod.py") == ["pkg/mod.py"]
