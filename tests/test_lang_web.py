"""Integration coverage for the LLT web language profile."""

from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.lang import WEB_PROFILE, get_profile  # noqa: E402
from llt.lang_web import _run_node_tests, _structural_checks  # noqa: E402
from llt.sandbox import Project  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")


def _project(tmp_path: Path, *files: str, verify_tests=()) -> Project:
    return Project(
        "web-test", root=tmp_path, direct=True, allow_globs=files,
        verify_tests=verify_tests, profile=WEB_PROFILE,
    )


def test_web_profile_is_registered_with_expected_capabilities():
    assert get_profile("web") is WEB_PROFILE
    assert WEB_PROFILE.name == "web"
    assert WEB_PROFILE.extensions == frozenset({".js", ".mjs", ".html", ".css"})
    assert WEB_PROFILE.snapshot_patterns == ("**/*.js", "**/*.mjs", "**/*.html", "**/*.css")
    assert WEB_PROFILE.run_tests is not None
    assert WEB_PROFILE.parse_blames is not None
    assert any("npm" in text.lower() and "install" in text.lower()
               for text in WEB_PROFILE.prompt_fragments)
    assert any("cdn" in text.lower() for text in WEB_PROFILE.prompt_fragments)


def test_real_node_test_runner_passes_and_rejects_syntax(tmp_path):
    project = _project(tmp_path, "app.js", "app.test.mjs")
    project.write("app.js", "export const twice = (value) => value * 2;\n")
    project.write(
        "app.test.mjs",
        "import test from 'node:test';\n"
        "import assert from 'node:assert/strict';\n"
        "import { twice } from './app.js';\n"
        "test('twice', () => assert.equal(twice(3), 6));\n",
    )
    (tmp_path / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")

    assert stages.run_validate(project, owned=["app.js", "app.test.mjs"]).ok
    project.write("app.test.mjs", "const broken = ;\n")
    result = stages.run_validate(project, owned=["app.js", "app.test.mjs"])
    assert not result.ok
    assert "node --check failed" in result.detail


def test_real_node_check_covers_inline_html_scripts(tmp_path):
    project = _project(tmp_path, "page.html")
    project.write("page.html", "<html><script>const answer = 42;</script></html>")
    assert _structural_checks(project, stages.DEFAULT_CONTRACT) == []

    project.write("page.html", "<html><script>const answer = ;</script></html>")
    findings = _structural_checks(project, stages.DEFAULT_CONTRACT)
    assert any("node --check failed" in str(finding) for finding in findings)


def test_structural_defects_are_rejected_by_run_validate(tmp_path):
    cases = {
        "empty.js": ("function unused() {}\n", "empty JavaScript function"),
        "todo.js": ("// TODO: finish this\nexport const x = 1;\n", "todo"),
        "broken.html": ("<script>const x = ;</script>\n", "node --check failed"),
        "broken.css": ("body { color: red;\n", "unclosed CSS brace"),
    }
    for rel, (source, expected) in cases.items():
        project = _project(tmp_path / rel.replace(".", "_"), rel)
        project.write(rel, source)
        result = stages.run_validate(project, owned=[rel])
        assert not result.ok, rel
        assert expected.lower() in result.detail.lower(), result.detail


def test_read_only_pytest_drives_validation_for_web_sources(tmp_path):
    project = _project(
        tmp_path, "index.html", "app.js", verify_tests=("spec_test_web.py",)
    )
    project.write("index.html", '<div id="answer"></div>\n')
    project.write("app.js", "export function answer() { return 42; }\n")
    (tmp_path / "spec_test_web.py").write_text(
        "from pathlib import Path\n\n"
        "def test_web_sources():\n"
        "    assert 'id=\"answer\"' in Path('index.html').read_text()\n"
        "    assert 'return 42' in Path('app.js').read_text()\n",
        encoding="utf-8",
    )
    result = stages.run_validate(project, owned=["index.html", "app.js"])
    assert result.ok, result.detail
    assert "1 test(s) passed" in result.detail


def test_node_test_with_no_tests_reports_zero_collected(tmp_path):
    project = _project(tmp_path, "app.js")
    project.write("app.js", "export const x = 1;\n")
    rc, output, collected = _run_node_tests(project, paths=["app.js"])
    assert rc != 0
    assert collected == 0
    assert "no JavaScript test targets" in output
