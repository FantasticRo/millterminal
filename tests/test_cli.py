"""The millterminal command: entry point, dispatch and packaging."""

import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_pyproject_metadata():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    proj = data["project"]
    assert proj["name"] == "millterminal"
    assert proj["version"] == "0.2.0"
    assert proj["requires-python"] == ">=3.11"
    assert proj["scripts"] == {"millterminal": "llt.cli:main"}
    assert "textual" not in " ".join(proj.get("dependencies", []))
    assert any(d.startswith("pytest") for d in proj["dependencies"])
    assert "llt/default_roster.json" in str(data["tool"]["setuptools"]["package-data"]) or \
        "default_roster.json" in data["tool"]["setuptools"]["package-data"]["llt"]


def test_old_launchers_are_gone():
    for old in ("localmill.py", "llt.py", "localmill.ps1", "llt.ps1", "requirements.txt"):
        assert not (ROOT / old).exists(), old


def test_help_works_without_textual():
    code = (
        "import sys; sys.modules['textual'] = None; "
        "from llt.cli import main; raise SystemExit(main(['--help']))"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "MillTerminal" in r.stdout
    assert "--headless" in r.stdout


def test_python_dash_m_help():
    r = subprocess.run([sys.executable, "-m", "llt", "--help"], cwd=ROOT,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "millterminal" in r.stdout


def test_subcommand_dispatch(monkeypatch):
    import types
    from llt import cli

    seen = {}
    fake = types.ModuleType("llt.doctor")
    fake.main = lambda rest: seen.setdefault("rest", rest) and 0
    monkeypatch.setitem(sys.modules, "llt.doctor", fake)
    assert cli.main(["doctor", "--x"]) == 0
    assert seen["rest"] == ["--x"]


def test_missing_subcommand_module_is_a_clean_error(monkeypatch, capsys):
    from llt import cli

    monkeypatch.setitem(sys.modules, "llt.run_json", None)
    monkeypatch.setitem(cli._SUBCOMMANDS, "run-json", ("llt.not_a_module", "main"))
    assert cli.main(["run-json"]) == 2
    assert "not available" in capsys.readouterr().err


def test_wheel_contains_default_roster(tmp_path):
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    r = subprocess.run([uv, "build", "--wheel", "--out-dir", str(tmp_path), str(ROOT)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    wheels = list(tmp_path.glob("millterminal-0.2.0-*.whl"))
    assert wheels, list(tmp_path.iterdir())
    with zipfile.ZipFile(wheels[0]) as z:
        names = z.namelist()
        assert "llt/default_roster.json" in names
        ep = [n for n in names if n.endswith("entry_points.txt")][0]
        assert "millterminal = llt.cli:main" in z.read(ep).decode()
