"""Configuration fields for auto-patch mode and the mutation gate."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.config import Contract  # noqa: E402
from llt.sandbox import Project  # noqa: E402


def test_project_auto_patch_default_is_zero(tmp_path: Path):
    p = Project("demo", tmp_path, direct=True)
    assert p.auto_patch_min_bytes == 0


def test_project_auto_patch_explicit_value(tmp_path: Path):
    p = Project("demo", tmp_path, direct=True, auto_patch_min_bytes=4096)
    assert p.auto_patch_min_bytes == 4096


def test_project_auto_patch_negative_clamped(tmp_path: Path):
    p = Project("demo", tmp_path, direct=True, auto_patch_min_bytes=-5)
    assert p.auto_patch_min_bytes == 0


def test_contract_mutation_defaults():
    c = Contract.from_dict({})
    assert c.mutation_check is False
    assert c.mutation_max_count == 3


def test_contract_mutation_explicit():
    c = Contract.from_dict({"mutation_check": True, "mutation_max_count": 4})
    assert c.mutation_check is True
    assert c.mutation_max_count == 4


def test_preexisting_big_file_is_target_across_retries(tmp_path: Path):
    (tmp_path / "mod.py").write_text("x = 1\n" * 1000, encoding="utf-8")
    p = Project("demo", tmp_path, direct=True, allow_globs=["mod.py"],
                auto_patch_min_bytes=4096)
    assert p.is_auto_patch_target("mod.py") is True
    p.write("mod.py", "y = 2\n" * 1000)
    assert p.is_auto_patch_target("mod.py") is True
    assert p.is_auto_patch_target("./mod.py") is True


def test_new_file_never_becomes_target(tmp_path: Path):
    p = Project("demo", tmp_path, direct=True, allow_globs=["new.py"],
                auto_patch_min_bytes=4096)
    assert p.is_auto_patch_target("new.py") is False
    p.write("new.py", "z = 3\n" * 2000)
    assert (tmp_path / "new.py").stat().st_size > 4096
    assert p.is_auto_patch_target("new.py") is False


def test_new_file_not_target_with_empty_globs(tmp_path: Path):
    (tmp_path / "old.py").write_text("x = 1\n" * 1000, encoding="utf-8")
    p = Project("demo", tmp_path, direct=True, auto_patch_min_bytes=4096)
    p.write("new.py", "z = 3\n" * 2000)
    assert p.is_auto_patch_target("new.py") is False
    assert p.is_auto_patch_target("old.py") is True


def test_small_preexisting_and_disabled(tmp_path: Path):
    (tmp_path / "s.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("x = 1\n" * 1000, encoding="utf-8")
    p = Project("demo", tmp_path, direct=True, allow_globs=["s.py", "b.py"],
                auto_patch_min_bytes=4096)
    assert p.is_auto_patch_target("s.py") is False
    off = Project("demo", tmp_path, direct=True, allow_globs=["b.py"])
    assert off.is_auto_patch_target("b.py") is False
