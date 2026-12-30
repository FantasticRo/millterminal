"""Web language profile for LocalMill."""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Collection
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .lang import LangProfile, register_profile
from .lang_detect import WEB_EXTS, is_test_path
from .lang_web_parse import (
    check_css_braces,
    check_html_structure,
    extract_inline_scripts,
    find_empty_js_functions,
    parse_node_test_output,
)
from .procutil import run_bounded

if TYPE_CHECKING:
    from .config import Contract
    from .sandbox import Project
    from .stages import Finding
else:
    Project = Any
    Contract = Any
    Finding = Any

NODE_TIMEOUT_S = 180


def _web_files(project: Project) -> list[tuple[str, Path]]:
    paths: dict[str, Path] = {}
    for pattern in ("**/*.js", "**/*.mjs", "**/*.html", "**/*.css"):
        for path in project.files(pattern):
            paths[project.rel(path)] = path
    return sorted(paths.items())


def _node_check(project: Project, rel: str, source: str) -> list[Finding]:
    from .stages import Finding, _clean_env

    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".js", encoding="utf-8", delete=False
        ) as handle:
            handle.write(source)
            temp_name = handle.name
        proc = run_bounded(
            ["node", "--check", temp_name],
            cwd=str(project.root),
            timeout_s=NODE_TIMEOUT_S,
            env=_clean_env(),
        )
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode:
            return [Finding(rel, f"node --check failed: {output or proc.returncode}")]
        return []
    except (OSError, subprocess.SubprocessError) as exc:
        return [Finding(rel, f"node --check could not run: {exc}")]
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def _structural_checks(project: Project, contract: Contract) -> list[Finding]:
    from .stages import Finding

    del contract
    findings: list[Finding] = []
    for rel, path in _web_files(project):
        source = path.read_text(encoding="utf-8", errors="replace")
        suffix = path.suffix.lower()
        if suffix in {".html"}:
            findings.extend(Finding(rel, text) for text in check_html_structure(source))
            scripts = extract_inline_scripts(source)
            for script in scripts:
                findings.extend(_node_check(project, rel, script))
                findings.extend(
                    Finding(rel, f"empty JavaScript function: {empty}")
                    for empty in find_empty_js_functions(script)
                )
        elif suffix == ".css":
            findings.extend(Finding(rel, text) for text in check_css_braces(source))
        elif suffix in {".js", ".mjs"}:
            findings.extend(_node_check(project, rel, source))
            findings.extend(
                Finding(rel, f"empty JavaScript function: {empty}")
                for empty in find_empty_js_functions(source)
            )
    return findings


def _node_test_targets(project: Project, paths: Collection[str] | None) -> list[str]:
    if paths is not None:
        candidates = [str(path) for path in paths]
    else:
        candidates = [rel for rel, _path in _web_files(project)]
    return sorted({path for path in candidates if is_test_path(path, "web")})


def _run_node_tests(
    project: Project, contract: Contract | None = None,
    paths: Collection[str] | None = None,
) -> tuple[int, str, int]:
    from .stages import _clean_env

    del contract
    targets = _node_test_targets(project, paths)
    if not targets:
        return 1, "node --test found no JavaScript test targets", 0
    try:
        proc = run_bounded(
            ["node", "--test", "--test-reporter=tap", *targets],
            cwd=str(project.root),
            timeout_s=NODE_TIMEOUT_S,
            env=_clean_env(),
        )
    except subprocess.TimeoutExpired:
        return 1, f"node --test exceeded {NODE_TIMEOUT_S}s and was killed", 0
    except OSError as exc:
        return 1, f"node --test could not run: {exc}", 0
    output = (proc.stdout or "") + (proc.stderr or "")
    parsed = parse_node_test_output(output)
    return proc.returncode, output, parsed["collected"]


def _run_web_tests(
    project: Project, contract: Contract | None = None,
    paths: Collection[str] | None = None,
) -> tuple[int, str, int]:
    from .stages import DEFAULT_CONTRACT, _run_pytest

    contract = contract or DEFAULT_CONTRACT
    read_only_py = [
        rel for rel in project.read_only_tests() if Path(rel).suffix.lower() == ".py"
    ]
    if read_only_py:
        return _run_pytest(project, contract, paths=read_only_py)
    return _run_node_tests(project, contract, paths=paths)


def _node_blames(output: str) -> set[str]:
    return set(parse_node_test_output(output)["blamed"])


WEB_PROFILE = LangProfile(
    name="web",
    extensions=WEB_EXTS,
    snapshot_patterns=("**/*.js", "**/*.mjs", "**/*.html", "**/*.css"),
    is_test_file=lambda rel: is_test_path(rel, "web"),
    structural_checks=(_structural_checks,),
    run_tests=_run_web_tests,
    parse_blames=_node_blames,
    prompt_fragments=(
        "1. The exact JavaScript functions or web APIs this chunk should expose, with "
        "their inputs and outputs.",
        "Use only JavaScript, HTML, and CSS facilities available to Node or the browser. "
        "Do not run npm install, add dependencies, or load external CDNs.",
        "a node:test test file",
        "Write idiomatic JavaScript and self-contained HTML/CSS. Never use npm installs "
        "or external CDNs.",
    ),
)

register_profile(WEB_PROFILE)
