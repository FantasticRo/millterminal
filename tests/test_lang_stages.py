"""Tests for language-profile routing in LLT stages."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.lang import LangProfile  # noqa: E402
from llt.sandbox import Project  # noqa: E402


class _PlanBackend:
    def __init__(self, text):
        self.text = text

    def call(self, *_args, **_kwargs):
        return stages.LLMResult(text=self.text, seconds=0.1, model="fake", role="extract")


def _web_profile() -> LangProfile:
    return LangProfile(
        name="web-test",
        extensions=frozenset({".js", ".css"}),
        snapshot_patterns=("**/*.js", "**/*.css"),
        is_test_file=lambda rel: rel.endswith((".test.js", ".spec.js")),
        structural_checks=(),
        run_tests=None,
        parse_blames=None,
        prompt_fragments=(
            "1. The exact JavaScript API signatures this chunk should expose.",
            "Use only the facilities available to Node.",
            "node:test test file",
            "Write idiomatic JavaScript.",
        ),
    )


def test_run_plan_preserves_non_python_extension_when_keep_paths_is_enabled():
    payload = '[{"name":"web","module":"src/App.js","spec":"s","acceptance":"a"},' \
              '{"name":"sharp","module":"src/App.cs","spec":"s","acceptance":"a"}]'
    result = stages.run_plan(
        stages.StageSpec("plan", "fake", "extract"),
        "goal",
        keep_paths=True,
        backend=_PlanBackend(payload),
    )

    assert result.ok
    assert [chunk["module"] for chunk in result.payload] == ["src/App.js", "src/App.cs"]


def test_language_agnostic_checks_cover_non_python_files(tmp_path):
    project = Project(
        "web",
        root=tmp_path,
        direct=True,
        allow_globs=("app.js",),
        profile=_web_profile(),
    )
    project.write(
        "app.js",
        "// TODO: finish this\n"
        "function leak(privateKey) { return privateKey.slice(0, 8); }\n"
        "const address = '0x1111111111111111111111111111111111111111';\n",
    )

    findings = {
        str(finding)
        for _headline, runner in stages._language_agnostic_checks(project, stages.DEFAULT_CONTRACT)
        for finding in runner()
    }

    assert any("todo" in finding.lower() for finding in findings)
    assert any("secret" in finding.lower() for finding in findings)
    assert any("invented" in finding.lower() and "0x111111" in finding for finding in findings)
