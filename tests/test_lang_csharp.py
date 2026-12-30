"""Integration coverage for the LLT C# language profile."""

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.lang import CSHARP_PROFILE, get_profile  # noqa: E402
from llt.lang_csharp import (  # noqa: E402
    CSHARP_TEST_TIMEOUT_S,
    _dotnet_diagnostic_findings,
    _dotnet_env,
    _csharp_files,
    _run_csharp_tests,
    _structural_checks,
    resolve_dotnet_exe,
)
from llt.sandbox import Project  # noqa: E402



def _has_sdk(exe):
    """A runtime-only install has a dotnet command but lists no SDK."""
    if exe is None:
        return False
    try:
        out = subprocess.run([exe, "--list-sdks"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0 and bool(out.stdout.strip())


_DOTNET = resolve_dotnet_exe()
needs_sdk = pytest.mark.skipif(not _has_sdk(_DOTNET), reason="a .NET SDK is required")


def _project(tmp_path: Path, *files: str) -> Project:
    return Project(
        "csharp-test", root=tmp_path, direct=True, allow_globs=files,
        profile=CSHARP_PROFILE,
    )


def _sdk_project(tmp_path: Path) -> Project:
    project_file = "Calc.Tests.csproj"
    files = (project_file, "Calc.cs", "CalcTests.cs")
    project = _project(tmp_path, *files)
    (tmp_path / project_file).write_text(
        """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
    <IsTestProject>true</IsTestProject>
    <OutputType>Library</OutputType>
  </PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.8.0" />
    <PackageReference Include="xunit" Version="2.5.3" />
    <PackageReference Include="xunit.runner.visualstudio" Version="2.5.3" />
  </ItemGroup>
</Project>
""",
        encoding="utf-8",
    )
    (tmp_path / "Calc.cs").write_text(
        "public static class Calc { public static int Twice(int n) => n * 2; }\n",
        encoding="utf-8",
    )
    (tmp_path / "CalcTests.cs").write_text(
        """using Xunit;
public class CalcTests {
    [Fact]
    public void TwiceTest() { Assert.Equal(6, Calc.Twice(3)); }
}
""",
        encoding="utf-8",
    )
    subprocess.run(
        [_DOTNET, "restore", project_file], cwd=tmp_path, check=True,
        capture_output=True, text=True, timeout=CSHARP_TEST_TIMEOUT_S,
    )
    return project


def test_csharp_profile_is_registered_with_expected_capabilities():
    assert get_profile("csharp") is CSHARP_PROFILE
    assert CSHARP_PROFILE.name == "csharp"
    assert CSHARP_PROFILE.extensions == frozenset({".cs"})
    assert CSHARP_PROFILE.snapshot_patterns == ("**/*.cs",)
    assert CSHARP_PROFILE.run_tests is not None
    assert CSHARP_PROFILE.parse_blames is not None
    assert CSHARP_TEST_TIMEOUT_S == 120
    assert any("nuget" in text.lower() for text in CSHARP_PROFILE.prompt_fragments)
    assert any("=== file:" in text.lower() for text in CSHARP_PROFILE.prompt_fragments)


def test_builtin_profile_imports_in_fresh_subprocess():
    root = Path(__file__).resolve().parents[1]
    for module in ("llt.lang_csharp", "llt.lang_web"):
        proc = subprocess.run(
            [sys.executable, "-c", f"import {module}"],
            cwd=root, capture_output=True, text=True,
        )
        assert proc.returncode == 0, proc.stderr


def test_dotnet_env_forwards_windows_sdk_variables(monkeypatch):
    monkeypatch.setenv("ProgramFiles", "C:/Program Files")
    monkeypatch.setenv("TEMP", "C:/temp/llt")
    env = _dotnet_env("dotnet.exe")
    assert env["ProgramFiles"] == "C:/Program Files"
    assert env["TEMP"] == "C:/temp/llt"


def test_resolve_dotnet_prefers_environment(monkeypatch):
    monkeypatch.setenv("LLT_DOTNET_EXE", "custom-dotnet.exe")
    assert resolve_dotnet_exe() == "custom-dotnet.exe"


@needs_sdk
def test_real_dotnet_build_and_test_pass(tmp_path):
    project = _sdk_project(tmp_path)
    result = stages.run_validate(
        project, owned=["Calc.Tests.csproj", "Calc.cs", "CalcTests.cs"]
    )
    assert result.ok, result.detail
    assert "1 test(s) passed" in result.detail


@needs_sdk
def test_compiler_error_is_attributed_to_exact_source_file(tmp_path):
    project = _sdk_project(tmp_path)
    (tmp_path / "Calc.cs").write_text(
        "public static class Calc { public static int Twice(int n) => missingName; }\n",
        encoding="utf-8",
    )
    result = stages.run_validate(project, owned=["Calc.Tests.csproj", "Calc.cs"])
    assert not result.ok
    assert "Calc.cs" in result.detail
    assert "CS0103" in result.detail
    assert result.payload is not None


def test_dotnet_diagnostic_finding_uses_project_relative_file(tmp_path):
    project = _project(tmp_path, "src/Calc.cs")
    project.write("src/Calc.cs", "class Calc {}\n")
    findings = _dotnet_diagnostic_findings(
        project, "src\\Calc.cs(4,2): error CS1002: ; expected [App.csproj]"
    )
    assert findings[0].rel == "src/Calc.cs"


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            "class Calc { int F() { throw new NotImplementedException(); } }\n",
            "NotImplementedException stub",
        ),
        ("// TODO: finish this\nclass Calc {}\n", "placeholder comment"),
    ],
)
def test_stub_and_placeholder_are_rejected_before_dotnet(tmp_path, monkeypatch, source, message):
    project = _project(tmp_path, "Calc.cs")
    project.write("Calc.cs", source)
    called = False

    def forbidden(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("dotnet must not run")

    monkeypatch.setattr("llt.lang_csharp.run_bounded", forbidden)
    findings = _structural_checks(project, stages.DEFAULT_CONTRACT)
    assert any(message.lower() in str(finding).lower() for finding in findings)
    result = stages.run_validate(project, owned=["Calc.cs"])
    assert not result.ok
    if "TODO" in source:
        assert "todo" in result.detail.lower()
    else:
        assert message.lower() in result.detail.lower()
    assert not called


@needs_sdk
def test_dotnet_runner_rejects_zero_collected(tmp_path):
    project = _project(tmp_path, "App.cs", "App.csproj")
    project.write(
        "App.csproj",
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>',
    )
    project.write("App.cs", "public class App {}\n")
    subprocess.run(
        [_DOTNET, "restore"], cwd=tmp_path, check=True,
        capture_output=True, text=True, timeout=CSHARP_TEST_TIMEOUT_S,
    )
    rc, output, collected = _run_csharp_tests(project, paths=["App.cs"])
    assert rc != 0
    assert collected == 0
    assert "test" in output.lower()


@needs_sdk
def test_real_dotnet_validate_with_read_only_test_outside_touch(tmp_path):
    _sdk_project(tmp_path)
    project = Project(
        "csharp-ro", root=tmp_path, direct=True,
        allow_globs=["Calc.cs"],
        verify_tests=["CalcTests.cs"],
        profile=CSHARP_PROFILE,
    )
    project.verify_argv = [
        str(_DOTNET), "test", "Calc.Tests.csproj", "--no-restore", "--filter", "FullyQualifiedName~CalcTests"
    ]
    result = stages.run_validate(project, owned=["Calc.cs"])
    assert result.ok, result.detail
    assert "1 test(s) passed" in result.detail


@needs_sdk
def test_real_dotnet_explicit_verify_test_failure_reports_collected_and_triggers_review(tmp_path):
    _sdk_project(tmp_path)
    (tmp_path / "Calc.cs").write_text(
        "public static class Calc { public static int Twice(int n) => n * 3; }\n",
        encoding="utf-8",
    )
    project = Project(
        "csharp-ro-fail", root=tmp_path, direct=True,
        allow_globs=["Calc.cs"],
        verify_tests=["CalcTests.cs"],
        profile=CSHARP_PROFILE,
    )
    project.verify_argv = [
        str(_DOTNET), "test", "Calc.Tests.csproj", "--no-restore", "--filter", "FullyQualifiedName~CalcTests"
    ]
    rc, output, collected = _run_csharp_tests(project, paths=["Calc.cs"])
    assert rc != 0
    assert collected == 1
    assert "TwiceTest" in output

    result = stages.run_validate(project, owned=["Calc.cs"])
    assert not result.ok
    assert result.detail.startswith("dotnet test exited ")
    assert "collected no tests" not in result.detail
    assert not stages.is_self_explanatory(result.detail)


_LEGACY_CSPROJ = """<?xml version="1.0" encoding="utf-8"?>
<Project ToolsVersion="15.0" xmlns="http://schemas.microsoft.com/developer/msbuild/2003">
  <ItemGroup>
    <Compile Include="Program.cs" />{extra}
  </ItemGroup>
</Project>
"""


def _legacy_project(tmp_path: Path, include_parser: bool) -> Project:
    project = _project(tmp_path, "App.csproj", "Program.cs", "AppCode/ProtocolArgumentParser.cs")
    extra = '\n    <Compile Include="AppCode\\ProtocolArgumentParser.cs" />' if include_parser else ""
    (tmp_path / "App.csproj").write_text(_LEGACY_CSPROJ.format(extra=extra), encoding="utf-8")
    project.write("Program.cs", "class Program { }\n")
    project.write("AppCode/ProtocolArgumentParser.cs", "class ProtocolArgumentParser { }\n")
    return project


def test_legacy_csproj_orphan_fails_before_dotnet(tmp_path, monkeypatch):
    project = _legacy_project(tmp_path, include_parser=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("dotnet must not run")

    monkeypatch.setattr("llt.lang_csharp.run_bounded", forbidden)
    findings = _structural_checks(project, stages.DEFAULT_CONTRACT)
    assert any(
        "AppCode/ProtocolArgumentParser.cs is missing from <Compile Include=...> "
        "in legacy project App.csproj" in str(f)
        for f in findings
    )
    result = stages.run_validate(project, owned=["AppCode/ProtocolArgumentParser.cs"])
    assert not result.ok
    assert "missing from <Compile Include" in result.detail


def test_legacy_csproj_with_included_file_has_no_orphan_finding(tmp_path):
    project = _legacy_project(tmp_path, include_parser=True)
    findings = _structural_checks(project, stages.DEFAULT_CONTRACT)
    assert not any("missing from <Compile Include" in str(f) for f in findings)


def test_legacy_csproj_and_cs_under_bin_obj_are_skipped(tmp_path):
    _legacy_project(tmp_path, include_parser=True)
    # Widen the globs so project.files() actually returns the excluded-dir files.
    project = _project(tmp_path, "**/*.cs", "**/*.csproj")
    (tmp_path / "obj" / "Debug").mkdir(parents=True, exist_ok=True)
    (tmp_path / "bin").mkdir(exist_ok=True)
    (tmp_path / "obj" / "Debug" / "Generated.cs").write_text("class G { }\n", encoding="utf-8")
    (tmp_path / "bin" / "Stale.cs").write_text("class S { }\n", encoding="utf-8")
    (tmp_path / "obj" / "Old.csproj").write_text(
        _LEGACY_CSPROJ.format(extra=""), encoding="utf-8"
    )
    visible = {rel for rel, _p in _csharp_files(project)}
    assert {"obj/Debug/Generated.cs", "bin/Stale.cs"} <= visible
    findings = _structural_checks(project, stages.DEFAULT_CONTRACT)
    assert not any("missing from <Compile Include" in str(f) for f in findings)


@needs_sdk
def test_sdk_csproj_has_no_orphan_finding(tmp_path):
    project = _sdk_project(tmp_path)
    project.write("Calc.cs", "class Calc { }\n")
    findings = _structural_checks(project, stages.DEFAULT_CONTRACT)
    assert not any("missing from <Compile Include" in str(f) for f in findings)


def _fake_run(returncode, stdout):
    def run(*_args, **_kwargs):
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")

    return run


def test_has_sdk_true_when_an_sdk_is_listed(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(0, "8.0.100 [C:\\sdk]\n"))
    assert _has_sdk("dotnet") is True


def test_has_sdk_false_for_empty_output(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(0, ""))
    assert _has_sdk("dotnet") is False


def test_has_sdk_false_for_non_zero_exit(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(1, "8.0.100 [C:\\sdk]\n"))
    assert _has_sdk("dotnet") is False


def test_has_sdk_false_for_none(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(0, "8.0.100 [x]\n"))
    assert _has_sdk(None) is False


def test_has_sdk_false_on_missing_command_or_timeout(monkeypatch):
    def missing(*_a, **_k):
        raise FileNotFoundError("dotnet")

    def slow(*_a, **_k):
        raise subprocess.TimeoutExpired("dotnet", 60)

    monkeypatch.setattr(subprocess, "run", missing)
    assert _has_sdk("dotnet") is False
    monkeypatch.setattr(subprocess, "run", slow)
    assert _has_sdk("dotnet") is False
