"""project-a/t02 (2026-10-09): a module in a folder that is not
a package, next to a same-named module file.

`report_tools/` has no `__init__.py` and holds `report_tools.py`.
The prompt named `report_tools` as an importable package, the builder
wrote `from report_tools.report_sources import get_source`,
and pytest failed it with `'report_tools' is not a package` -- while
`_import_scan` refused the bare `from report_sources import ...` that does
work. Two attempts, byte-identical rebuilds, card blocked.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.config import Contract  # noqa: E402
from llt.sandbox import Project  # noqa: E402

TOUCH = ("report_tools/report_sources.py",
         "report_tools/test_report_sources.py")
MODULE = "def get_source(name):\n    return {}\n"


@pytest.fixture
def repo(tmp_path) -> Project:
    (tmp_path / "report_tools").mkdir()
    (tmp_path / "report_tools" / "report_tools.py").write_text("x = 1\n")
    return Project("demo", root=tmp_path, direct=True, allow_globs=TOUCH,
                   quarantine_enabled=False)


def _write(project: Project, test_src: str) -> None:
    (project.root / TOUCH[0]).write_text(MODULE)
    (project.root / TOUCH[1]).write_text(test_src + "\n\ndef test_x():\n    assert get_source('a') == {}\n")


def _scan(project: Project) -> list[str]:
    return stages._import_scan(project, Contract(name="strict"))


def test_the_prompt_names_the_module_not_the_shadowed_folder(repo):
    names = stages._first_party_names(repo)

    assert "report_sources" in names
    assert "report_tools" not in names


def test_the_bare_sibling_import_is_allowed(repo):
    _write(repo, "from report_sources import get_source")

    assert _scan(repo) == []


@pytest.mark.parametrize("line", [
    "from report_tools.report_sources import get_source",
    "import report_tools.report_sources",
    "from report_tools import report_sources",
])
def test_the_dotted_import_through_the_shadowed_folder_is_refused_with_the_fix(repo, line):
    _write(repo, line)

    (problem,) = _scan(repo)

    assert "not a package" in problem
    assert "`from report_sources import ...`" in problem


def test_importing_the_shadowing_module_itself_is_fine(repo):
    """`import report_tools` from inside the folder IS the module file,
    which is what the cards that edit report_tools.py want."""
    _write(repo, "import report_tools\nfrom report_sources import get_source")

    assert _scan(repo) == []


def test_a_real_package_folder_keeps_its_dotted_name(tmp_path):
    (tmp_path / "telemetry").mkdir()
    (tmp_path / "telemetry" / "__init__.py").write_text("")
    project = Project("demo", root=tmp_path, direct=True,
                      allow_globs=("telemetry/contract.py",), quarantine_enabled=False)

    names = stages._first_party_names(project)

    assert "telemetry" in names
    assert "contract" not in names, "inside a package the bare stem does not resolve"


def test_the_bare_import_really_runs_under_pytest(repo):
    """The point of allowing it: the import the gate now permits is the one
    pytest actually resolves, through the loop's own runner."""
    _write(repo, "from report_sources import get_source")

    rc, out, _ = stages._run_pytest(repo, Contract(name="strict"), paths=[TOUCH[1]])

    assert rc == 0, out


# --- t12 (2026-10-11): the fix is applied, not just described ---------------
# The scan's message above was read seven times per chunk across four attempts
# and never followed, so `run_build` now rewrites these imports itself.

@pytest.mark.parametrize("line, fixed", [
    ("from report_tools.report_sources import get_source",
     "from report_sources import get_source"),
    ("import report_tools.report_sources as m",
     "import report_sources as m"),
    ("from report_tools import report_sources",
     "import report_sources"),
    ("from report_tools import report_sources as d",
     "import report_sources as d"),
    ("    from report_tools.report_sources import (\n        get_source,\n    )",
     "    from report_sources import (\n        get_source,\n    )"),
])
def test_autofix_rewrites_each_refused_shape_to_the_bare_import(repo, line, fixed):
    (repo.root / TOUCH[0]).write_text(MODULE)
    src = f"def f():\n{line}\n" if line.startswith(" ") else line + "\n"

    out, fixes = stages._autofix_shadowed_imports(repo, src)

    assert fixed in out
    assert "report_tools" not in out
    assert len(fixes) == 1


def test_autofix_leaves_an_unaliased_dotted_import_for_the_scan(repo):
    """`import X.mod` is used as `X.mod.f()`; rewriting the import alone breaks it."""
    src = "import report_tools.report_sources\n"

    assert stages._autofix_shadowed_imports(repo, src) == (src, [])


@pytest.mark.parametrize("src", [
    "import report_tools\n",                      # the shadowing module itself
    "from report_tools import x\n",               # a NAME in that module, not a file
    "from os.path import join\n",
    "def broken(:\n",                                     # compile check owns this
])
def test_autofix_leaves_everything_else_alone(repo, src):
    assert stages._autofix_shadowed_imports(repo, src) == (src, [])


def test_autofixed_test_file_passes_the_scan_and_really_runs_under_pytest(repo):
    (repo.root / TOUCH[0]).write_text(MODULE)
    bad = ("from report_tools.report_sources import get_source\n\n"
           "def test_x():\n    assert get_source('a') == {}\n")
    good, _ = stages._autofix_shadowed_imports(repo, bad)
    (repo.root / TOUCH[1]).write_text(good)

    assert _scan(repo) == []
    import subprocess
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", TOUCH[1]],
                       cwd=repo.root, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_run_build_writes_the_autofixed_file_and_says_so(repo, monkeypatch):
    """The wiring, not just the helper: what lands on disk is the bare import."""
    (repo.root / TOUCH[0]).write_text(MODULE)
    reply = (f"=== FILE: {TOUCH[1]} ===\n"
             "from report_tools.report_sources import get_source\n\n"
             "def test_x():\n    assert get_source('a') == {}\n=== END ===")
    monkeypatch.setattr(stages, "call", lambda spec, prompt, **k: stages.LLMResult(
        text=reply, seconds=1.0, model="fake", role="codegen"))
    chunk = type("C", (), {"idx": 1, "module": TOUCH[1], "name": "n",
                           "spec": "s", "acceptance": "a"})()

    r = stages.run_build(stages.StageSpec(name="build", model="fake", role="codegen"),
                         "goal", chunk, repo)

    assert r.ok, r.detail
    on_disk = (repo.root / TOUCH[1]).read_text()
    assert on_disk.startswith("from report_sources import get_source")
    assert "autofixed shadowed import" in r.detail
