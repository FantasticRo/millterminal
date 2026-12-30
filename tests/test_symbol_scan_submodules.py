"""_symbol_scan verifies nested submodule imports and hints at the right submodule."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import gates_python  # noqa: E402
from llt.config import Contract  # noqa: E402
from llt.sandbox import Project  # noqa: E402

PKG = "symscan_pkg_t17"


@pytest.fixture
def project(tmp_path, monkeypatch) -> Project:
    pkg = tmp_path / "libs" / PKG
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "q96.py").write_text(
        "Q96 = 2 ** 96\n\ndef amounts_for_liquidity(x):\n    return x\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(tmp_path / "libs"))
    importlib.invalidate_caches()
    return Project("demo", root=tmp_path / "workspace")


def _scan(project: Project, src: str) -> list:
    project.write("m.py", src)
    return gates_python._symbol_scan(project, Contract(allow_imports=frozenset({PKG})))


def test_root_import_of_submodule_symbol_hints_exact_path(project):
    found = _scan(project, f"from {PKG} import Q96\n")
    assert len(found) == 1
    assert f"use `from {PKG}.q96 import Q96`" in found[0]


def test_lowercase_name_hints_exact_case(project):
    found = _scan(project, f"from {PKG} import q96_x\nfrom {PKG} import AMOUNTS_FOR_LIQUIDITY\n")
    assert any(f"use `from {PKG}.q96 import amounts_for_liquidity`" in f for f in found)


def test_valid_nested_import_passes(project):
    assert _scan(project, f"from {PKG}.q96 import amounts_for_liquidity\n") == []


def test_nested_import_of_missing_name_is_refused(project):
    found = _scan(project, f"from {PKG}.q96 import nope\n")
    assert len(found) == 1
    assert "nope" in found[0]


def test_submodule_import_from_root_still_passes(project):
    assert _scan(project, f"from {PKG} import q96\n") == []


def test_preexisting_import_and_worktree_submodule_exempted(tmp_path, monkeypatch):
    pkg = tmp_path / "libs" / PKG
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "libs"))
    importlib.invalidate_caches()

    ws = tmp_path / "ws"
    ws.mkdir()
    # Pre-existing legacy import in baseline file should not block unrelated edits
    (ws / "m.py").write_text(f"from {PKG} import legacy_missing\nX = 1\n", encoding="utf-8")
    # Local submodule inside worktree root should also pass even if host venv lacks it
    (ws / PKG).mkdir()
    (ws / PKG / "local_sub.py").write_text("Y = 2\n", encoding="utf-8")

    proj = Project("demo", root=ws, direct=True, allow_globs=("m.py",))
    proj.write("m.py", f"from {PKG} import legacy_missing\nfrom {PKG} import local_sub\nX = 2\n")
    assert gates_python._symbol_scan(proj, Contract(allow_imports=frozenset({PKG}))) == []


def test_touched_package_folder_is_allowed_for_sibling_imports(tmp_path):
    ws = tmp_path / "ws2"
    (ws / "desk_app").mkdir(parents=True)
    (ws / "desk_app" / "access_rules.py").write_text("X = 1\n", encoding="utf-8")
    proj = Project("demo", root=ws, direct=True, allow_globs=("desk_app/migrate.py",))
    proj.write("desk_app/migrate.py", "from desk_app import access_rules\n")
    assert gates_python._import_scan(proj, Contract()) == []
