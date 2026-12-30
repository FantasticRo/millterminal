"""C# language profile for LocalMill."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .lang import LangProfile, register_profile
from .lang_csharp_parse import (
    check_csharp_structure,
    parse_dotnet_diagnostics,
    parse_dotnet_test_output,
)
from .lang_detect import CSHARP_EXTS, is_test_path
from .procutil import run_bounded

if TYPE_CHECKING:
    from .config import Contract
    from .sandbox import Project
    from .stages import Finding
else:
    Project = Any
    Contract = Any
    Finding = Any

CSHARP_TEST_TIMEOUT_S = 120


def resolve_dotnet_exe() -> str | None:
    """Resolve the .NET SDK executable without invoking package installation."""
    configured = os.environ.get("LLT_DOTNET_EXE")
    if configured:
        return configured
    return shutil.which("dotnet")


def _csharp_files(project: Project) -> list[tuple[str, Path]]:
    return sorted((project.rel(path), path) for path in project.files("**/*.cs"))


def _structural_checks(project: Project, contract: Contract) -> list[Finding]:
    from .stages import Finding

    del contract
    findings: list[Finding] = []
    for rel, path in _csharp_files(project):
        source = path.read_text(encoding="utf-8", errors="replace")
        findings.extend(Finding(rel, text) for text in check_csharp_structure(source))
    findings.extend(_legacy_csproj_orphan_findings(project))
    return findings


def _load_csproj_audit() -> Any:
    from . import csproj_audit
    return csproj_audit


_EXCLUDED_DIRS = frozenset({
    "bin", "obj", ".git", ".vs", "node_modules", "packages", "testresults",
})


def _in_excluded_dir(rel: str) -> bool:
    """True when a project-relative path sits under a build/output directory."""
    parts = rel.replace("\\", "/").split("/")[:-1]
    return any(part.lower() in _EXCLUDED_DIRS for part in parts)


def _legacy_csproj_orphan_findings(project: Project) -> list[Finding]:
    from .stages import Finding

    audit = _load_csproj_audit()
    root = project.root.resolve()
    cs_rels = [
        rel for rel, _path in _csharp_files(project) if not _in_excluded_dir(rel)
    ]
    findings: list[Finding] = []
    for csproj in sorted(root.rglob("*.csproj")):
        try:
            rel_csproj = csproj.resolve().relative_to(root).as_posix()
            xml = csproj.read_text(encoding="utf-8-sig", errors="replace")
        except (OSError, ValueError):
            continue
        if _in_excluded_dir(rel_csproj):
            continue
        if not audit.is_legacy_csproj(xml):
            continue
        base = Path(rel_csproj).parent.as_posix()
        prefix = "" if base == "." else base + "/"
        under = [rel[len(prefix):] for rel in cs_rels if rel.startswith(prefix)]
        for orphan in audit.find_orphan_cs_files(xml, under):
            rel_cs = prefix + orphan
            findings.append(Finding(
                rel_cs,
                f"{rel_cs} is missing from <Compile Include=...> in legacy project {rel_csproj}",
            ))
    return findings


def _nearest_build_target(project: Project, paths: Collection[str] | None) -> Path | None:
    candidates = list(paths or ())
    if not candidates:
        candidates = [rel for rel, _path in _csharp_files(project)]
    root = project.root.resolve()
    starts: list[Path] = []
    for path in candidates:
        if Path(path).suffix.lower() != ".cs":
            continue
        candidate = (root / str(path).replace("\\", "/").lstrip("/")).resolve()
        if candidate == root or root in candidate.parents:
            starts.append(candidate.parent)
    for start in starts:
        current = start.resolve()
        while current == root or root in current.parents:
            for pattern in ("*.csproj", "*.sln"):
                matches = sorted(current.glob(pattern))
                if matches:
                    return matches[0]
            if current == root:
                break
            current = current.parent
    return None


def _normalize_diagnostic_file(project: Project, raw: str) -> str:
    normalized = raw.replace("\\", "/")
    path = Path(raw)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(project.root.resolve()).as_posix()
        except (OSError, ValueError):
            pass
    for rel, _source in _csharp_files(project):
        if rel == normalized.lstrip("./") or rel.endswith("/" + normalized.lstrip("./")):
            return rel
    return normalized.lstrip("./")


def _dotnet_diagnostic_findings(project: Project, output: str) -> list[Finding]:
    from .stages import Finding

    return [
        Finding(
            _normalize_diagnostic_file(project, diagnostic["file"]),
            f"line {diagnostic['line']}, col {diagnostic['col']}: "
            f"{diagnostic['code']}: {diagnostic['msg']}",
        )
        for diagnostic in parse_dotnet_diagnostics(output)
    ]


def _explicit_verify_argv(project: Project) -> list[str] | None:
    raw = getattr(project, "verify_argv", None)
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = shlex.split(raw, posix=os.name != "nt")
    argv = _strip_leading_dotnet_exe([str(part) for part in raw])
    return argv or None


def _target_args(project: Project, paths: Collection[str] | None) -> list[str]:
    target = _nearest_build_target(project, paths)
    return [str(target)] if target is not None else []


def _dotnet_env(dotnet_exe: str) -> dict[str, str]:
    from .stages import _clean_env

    env = _clean_env()
    for key in (
        "DOTNET_ROOT", "DOTNET_ROOT(x86)", "DOTNET_CLI_HOME", "NUGET_PACKAGES",
        "ProgramFiles", "ProgramFiles(x86)", "CommonProgramFiles",
        "CommonProgramFiles(x86)", "ProgramData", "TEMP", "TMP",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    dotnet_path = Path(dotnet_exe)
    if dotnet_path.is_file():
        dotnet_dir = str(dotnet_path.resolve().parent)
        env.setdefault("DOTNET_ROOT", dotnet_dir)
        env["PATH"] = dotnet_dir + os.pathsep + env.get("PATH", "")
    env.setdefault("DOTNET_CLI_TELEMETRY_OPTOUT", "1")
    env.setdefault("DOTNET_NOLOGO", "1")
    return env


def _strip_leading_dotnet_exe(argv: list[str]) -> list[str]:
    if argv and Path(str(argv[0])).stem.lower() == "dotnet":
        return argv[1:]
    return argv


def _run_dotnet(
    argv: Sequence[str], project: Project, target_args: Collection[str] = (),
) -> tuple[int, str, int]:
    dotnet = resolve_dotnet_exe()
    if dotnet is None:
        return 1, "dotnet SDK executable could not be resolved", 0
    try:
        proc = run_bounded(
            [dotnet, *argv, *target_args],
            cwd=str(project.root),
            timeout_s=CSHARP_TEST_TIMEOUT_S,
            env=_dotnet_env(dotnet),
        )
    except subprocess.TimeoutExpired:
        return 1, f"dotnet {' '.join(argv)} exceeded {CSHARP_TEST_TIMEOUT_S}s and was killed", 0
    except OSError as exc:
        return 1, f"dotnet {' '.join(argv)} could not run: {exc}", 0
    return proc.returncode, (proc.stdout or "") + (proc.stderr or ""), 0


def _run_csharp_tests(
    project: Project, contract: Contract | None = None,
    paths: Collection[str] | None = None,
) -> tuple[int, str, int]:
    """Build the nearest C# project, then run its tests with no implicit restore."""
    del contract
    explicit = _explicit_verify_argv(project)
    target_args = _target_args(project, paths)
    if explicit is not None:
        build_args = explicit
        test_args: list[str] | None = None
    else:
        if not target_args:
            return 1, "dotnet build found no .csproj or .sln for touched C# files", 0
        build_args = ["build", "--no-restore", "-v", "quiet"]
        test_args = ["test", "--no-build", "--no-restore"]

    rc, build_output, _ = _run_dotnet(build_args, project, [] if explicit else target_args)
    if rc != 0:
        if test_args is None:
            parsed = parse_dotnet_test_output(build_output)
            if parsed["collected"]:
                return rc, build_output, parsed["collected"]
        target = Path(target_args[0]) if target_args else None
        assets = target.parent / "obj" / "project.assets.json" if target else None
        if explicit is None and assets is not None and target is not None and not assets.exists():
            restore_rc, restore_output, _ = _run_dotnet(["restore"], project, target_args)
            build_output += "\n" + restore_output
            if restore_rc == 0:
                rc, rebuilt_output, _ = _run_dotnet(build_args, project, target_args)
                build_output += "\n" + rebuilt_output
        if rc != 0:
            findings = _dotnet_diagnostic_findings(project, build_output)
            if findings:
                build_output += "\n" + "\n".join(
                    f"ATTRIBUTION {finding.rel}: {finding}" for finding in findings
                )
            return rc, build_output, 0

    if test_args is None:
        parsed = parse_dotnet_test_output(build_output)
        if not parsed["collected"]:
            return 1, build_output, 0
        return 0 if rc == 0 and parsed["failed"] == 0 else rc or 1, build_output, parsed["collected"]

    scoped = _scoped_filters(paths)
    if scoped:
        test_args += ["--filter", "|".join(scoped)]
    test_rc, test_output, _ = _run_dotnet(test_args, project, target_args)
    parsed = parse_dotnet_test_output(test_output)
    combined = build_output + "\n" + test_output
    if parsed["collected"] == 0:
        return 1, combined + "\ndotnet test collected no tests", 0
    return test_rc, combined, parsed["collected"]


def _scoped_filters(paths: Collection[str] | None) -> list[str]:
    if paths is None:
        return []
    return sorted(
        {
            Path(path).stem.replace(".Tests", "Tests")
            for path in paths
            if is_test_path(str(path), "csharp")
        }
    )


def _dotnet_blames(output: str) -> set[str]:
    return {diagnostic["file"] for diagnostic in parse_dotnet_diagnostics(output)}


CSHARP_PROFILE = LangProfile(
    name="csharp",
    extensions=CSHARP_EXTS,
    snapshot_patterns=("**/*.cs",),
    is_test_file=lambda rel: is_test_path(rel, "csharp"),
    structural_checks=(_structural_checks,),
    run_tests=_run_csharp_tests,
    parse_blames=_dotnet_blames,
    prompt_fragments=(
        "1. The exact C# types and members this chunk should expose, with their C# "
        "parameter and return types.",
        "Use C# syntax and APIs from the existing .NET SDK. Do not run NuGet installs "
        "or add package dependencies.",
        "a C# test file",
        "Write idiomatic C# source and use exact === FILE: ... === delimiters. Never "
        "install NuGet packages or change dependencies.",
    ),
)

register_profile(CSHARP_PROFILE)
