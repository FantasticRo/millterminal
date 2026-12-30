"""Regression tests for the prompt-template module split."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


PROMPT_NAMES = (
    "PLAN_PROMPT",
    "RESEARCH_PROMPT",
    "BUILD_PROMPT",
    "BUILD_SYSTEM",
    "FORMAT_FEEDBACK",
    "BUILD_PROMPT_INREPO",
    "FORMAT_FEEDBACK_INREPO",
    "BUILD_PROMPT_INREPO_MULTI",
    "FORMAT_FEEDBACK_INREPO_MULTI",
    "NO_SECTIONS",
    "SPLICE_PROMPT",
    "SPLICE_SYSTEM",
    "RETRY_FEEDBACK",
    "HISTORY_BLOCK",
    "PLAN_ADDRESS_REDACTION",
    "REVIEW_PASS_PROMPT",
    "REVIEW_FAIL_PROMPT",
    "WRITABLE_BLOCK",
)


def test_prompts_imports_cleanly_without_importing_stages() -> None:
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import llt.prompts; "
                "assert 'llt.stages' not in sys.modules"
            ),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_stages_reexports_prompt_bindings_identically() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from llt import prompts, stages

        for name in PROMPT_NAMES:
            stage_value = getattr(stages, name)
            prompt_value = getattr(prompts, name)
            assert stage_value is prompt_value or stage_value == prompt_value, name
    finally:
        sys.path.pop(0)


def test_stages_remains_under_split_limit_and_reexports_gates() -> None:
    root = Path(__file__).resolve().parents[1]
    assert len((root / "llt" / "stages.py").read_text(encoding="utf-8").splitlines()) < 1350

    sys.path.insert(0, str(root))
    try:
        from llt import gates_python, stages

        for name in (
            "Finding", "Debris", "as_debris", "_split_findings", "_compile_check",
            "_is_stub_body", "_EVM_ADDRESS", "_BECH32_ADDRESS",
            "_fabricated_address", "_fabricated_bech32", "_fabrication_advice",
            "_fabrication_scan", "_local_module_names", "_bare_module_names",
            "_shadowed_folders", "_first_party_names", "_import_scan",
            "_autofix_shadowed_imports", "_module_symbols", "_symbol_scan",
            "_defined_names", "_missing_import_scan", "_PLACEHOLDER_COMMENT",
            "_project_files", "_placeholder_comment_scan", "_SECRET_HINTS",
            "_is_secret_name", "_secret_leak_scan", "_exposed_taint",
            "_assertion_scan", "_stub_scan", "_language_agnostic_checks",
            "_python_structural_checks", "_structural_checks",
        ):
            assert getattr(stages, name) is getattr(gates_python, name)
    finally:
        sys.path.pop(0)


def test_stages_call_remains_a_monkeypatchable_seam(monkeypatch) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from llt import stages
        from llt.config import StageSpec

        expected = stages.LLMResult(
            text='{"chunks": [{"name": "x", "module": "x.py", "spec": "x"}]}',
            seconds=0, model="x", role="extract",
        )
        seen = {}

        def fake(spec, prompt, **kwargs):
            seen["spec"] = spec
            return expected

        monkeypatch.setattr(stages, "call", fake)
        result = stages.run_plan(StageSpec(name="plan", model="x", role="extract"), "goal")
        assert seen["spec"].name == "plan"
        assert result.ok
    finally:
        sys.path.pop(0)
