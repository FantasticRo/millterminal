"""README, example, policies and CI stay true to the repo."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")


def _readme_commands():
    cmds = []
    for line in README.splitlines():
        line = line.strip()
        m = re.search(r"(?:^|\|\s*)(millterminal\s+\S.*)$", line)
        if m and not line.startswith("#"):
            cmds.append(m.group(1))
    return cmds


def test_license_is_apache_text():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in text and "Version 2.0" in text


def test_readme_has_commands():
    assert any(c.startswith("millterminal doctor") for c in _readme_commands())
    assert any(c.startswith("millterminal run-json") for c in _readme_commands())


def test_every_readme_command_exists():
    from llt import cli

    help_text = subprocess.run(
        [sys.executable, "-m", "llt", "--help"], cwd=ROOT, capture_output=True, text=True
    ).stdout
    for cmd in _readme_commands():
        tokens = cmd.split()[1:]
        first = tokens[0]
        if first.startswith("-"):
            assert first in help_text, cmd
        else:
            assert first in cli._SUBCOMMANDS, cmd


def test_linked_files_exist():
    for target in re.findall(r"\]\(([^)#\s]+)\)", README):
        if "://" in target:
            continue
        assert (ROOT / target).exists(), target


def test_readme_claims():
    low = README.lower()
    assert "experimental" in low and "c#" in low
    assert "not a security boundary" in low
    assert "container or a virtual machine" in low
    for word in ("faster", "fastest", "success rate", "tokens per second", "% of"):
        assert word not in low


def test_hardware_presets():
    text = (ROOT / "docs" / "hardware.md").read_text(encoding="utf-8")
    for gb in ("8 GB", "12 GB", "24 GB"):
        row = next(l for l in text.splitlines() if l.startswith(f"| {gb}"))
        assert "untested" in row or "measured" in row


def test_example_fails_before_fix():
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "examples/calc/tests", "-q", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert r.returncode == 1, r.stdout
    assert "test_average" in r.stdout


def test_example_request_is_valid():
    import json

    req = json.loads((ROOT / "examples/calc/request.json").read_text(encoding="utf-8"))
    assert req["protocol"] == 1
    assert req["allowed_files"] == ["calc.py"]
    assert (ROOT / "examples/calc" / req["read_only_tests"][0]).exists()
    assert isinstance(req["verify"], list)


def test_test_extra_covers_what_the_tests_import():
    """The README and CI install only `.[test]`, so it must be enough on its own."""
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    listed = {
        re.split(r"[\[<>=!~ ;]", dep)[0].lower()
        for dep in project["dependencies"] + project["optional-dependencies"]["test"]
    }
    needed = {"pytest", "pytest-asyncio", "textual", "requests", "eth-utils", "eth-abi", "eth-hash"}
    assert needed <= listed, sorted(needed - listed)


def test_workflow_parses():
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    job = wf["jobs"]["test"]
    matrix = job["strategy"]["matrix"]
    assert {"ubuntu-latest", "windows-latest"} <= set(matrix["os"])
    assert {"3.11", "3.12"} <= set(matrix["python-version"])
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "secrets." not in text


def test_workflow_text_checks_without_yaml():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "windows-latest" in text and "ubuntu-latest" in text
    assert '"3.11"' in text and '"3.12"' in text
    assert "secrets." not in text and "LLT_MODEL" not in text
