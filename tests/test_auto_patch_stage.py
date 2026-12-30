"""t14: auto-patch build, short tracebacks and the AST mutation micro-gate."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.config import Contract  # noqa: E402
from llt.sandbox import Project  # noqa: E402


def _chunk(module):
    return SimpleNamespace(idx=1, name="c", spec="change add", acceptance="adds",
                           module=module)


def _big_source() -> str:
    parts = ["def add(a, b):\n    return a - b\n"]
    for i in range(400):
        parts.append(f"\ndef filler_{i}(x):\n    return x + {i}  # padding padding padding\n")
    return "".join(parts)


def test_auto_patch_edits_module_over_16kb(tmp_path, monkeypatch):
    src = _big_source()
    assert len(src.encode()) > 16000
    (tmp_path / "big.py").write_text(src, encoding="utf-8")
    project = Project("demo", root=tmp_path, direct=True, allow_globs=("big.py",),
                      auto_patch_min_bytes=4096)
    seen = {}

    def fake_call(spec, prompt, **kw):
        seen["prompt"] = prompt
        reply = "=== REPLACE: add ===\ndef add(a, b):\n    return a + b\n=== END ===\n"
        return stages.LLMResult(text=reply, role="codegen", model="m", seconds=0.1)

    monkeypatch.setattr(stages, "call", fake_call)
    res = stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal",
                           _chunk("big.py"), project)
    assert res.ok, res.detail
    out = (tmp_path / "big.py").read_text(encoding="utf-8")
    assert "return a + b" in out and "return a - b" not in out
    assert "def filler_399(x):" in out
    assert "add" in seen["prompt"]


def test_auto_patch_prompt_includes_read_only_spec_tests(tmp_path, monkeypatch):
    src = _big_source()
    (tmp_path / "big.py").write_text(src, encoding="utf-8")
    (tmp_path / "test_big.py").write_text("def test_exact_sentinel_42(): assert add(40, 2) == 42\n", encoding="utf-8")
    project = Project("demo", root=tmp_path, direct=True, allow_globs=("big.py",),
                      verify_tests=("test_big.py",), auto_patch_min_bytes=4096)
    seen = {}

    def fake_call(spec, prompt, **kw):
        seen["prompt"] = prompt
        return stages.LLMResult(
            text="=== REPLACE: add ===\ndef add(a, b):\n    return a + b\n=== END ===\n",
            role="codegen", model="m", seconds=0.1,
        )

    monkeypatch.setattr(stages, "call", fake_call)
    res = stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal",
                           _chunk("big.py"), project)
    assert res.ok, res.detail
    assert "test_exact_sentinel_42" in seen["prompt"]


def test_small_threshold_zero_keeps_whole_file_path(tmp_path, monkeypatch):
    (tmp_path / "big.py").write_text(_big_source(), encoding="utf-8")
    project = Project("demo", root=tmp_path, direct=True, allow_globs=("big.py",))
    monkeypatch.setattr(stages, "call", lambda s, p, **kw: stages.LLMResult(
        text="=== FILE: big.py ===\ndef add(a, b):\n    return a + b\n",
        role="codegen", model="m", seconds=0.1))
    res = stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal",
                           _chunk("big.py"), project)
    assert res.ok and res.detail.startswith("wrote")


def _taut_project(tmp_path, read_only=()):
    (tmp_path / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "test_mod.py").write_text(
        "from mod import f\n\n\ndef test_f():\n    f()\n", encoding="utf-8")
    return Project("demo", root=tmp_path, direct=True,
                   allow_globs=("mod.py", "test_mod.py"))


def test_tautological_tests_rejected_and_module_restored(tmp_path):
    project = _taut_project(tmp_path)
    before = (tmp_path / "mod.py").read_bytes()
    contract = Contract.from_dict({"mutation_check": True, "mutation_max_count": 3})
    res = stages.run_validate(project, _chunk("mod.py"), contract,
                              owned=["mod.py", "test_mod.py"])
    assert not res.ok and "tautological" in res.detail
    assert (tmp_path / "mod.py").read_bytes() == before


def test_mutation_check_off_passes_and_strong_tests_pass(tmp_path):
    project = _taut_project(tmp_path)
    res = stages.run_validate(project, _chunk("mod.py"), Contract.from_dict({}),
                              owned=["mod.py", "test_mod.py"])
    assert res.ok, res.detail
    (tmp_path / "test_mod.py").write_text(
        "from mod import f\n\n\ndef test_f():\n    assert f() == 1\n", encoding="utf-8")
    contract = Contract.from_dict({"mutation_check": True})
    res = stages.run_validate(project, _chunk("mod.py"), contract,
                              owned=["mod.py", "test_mod.py"])
    assert res.ok, res.detail


def test_read_only_tests_bypass_mutation_gate(tmp_path):
    project = _taut_project(tmp_path)
    project.read_only_tests = lambda: ["test_mod.py"]
    contract = Contract.from_dict({"mutation_check": True})
    res = stages.run_validate(project, _chunk("mod.py"), contract, owned=["mod.py"])
    assert res.ok, res.detail


# ---- t14: focused context, pre-write syntax check, read-only blame guard ----

def _run_auto_patch(tmp_path, monkeypatch, reply, src=None):
    (tmp_path / "big.py").write_text(src or _big_source(), encoding="utf-8")
    project = Project("demo", root=tmp_path, direct=True, allow_globs=("big.py",),
                      auto_patch_min_bytes=4096)
    seen = {}

    def fake_call(spec, prompt, **kw):
        seen["prompt"] = prompt
        return stages.LLMResult(text=reply, role="codegen", model="m", seconds=0.1)

    monkeypatch.setattr(stages, "call", fake_call)
    res = stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal",
                           _chunk("big.py"), project)
    return res, seen["prompt"]


def test_auto_patch_focuses_context_over_16kb(tmp_path, monkeypatch):
    src = _big_source()
    assert len(src.encode()) > 16384
    reply = "=== REPLACE: add ===\ndef add(a, b):\n    return a + b\n=== END ===\n"
    res, prompt = _run_auto_patch(tmp_path, monkeypatch, reply, src)
    assert res.ok, res.detail
    assert "def add(a, b)" in prompt
    assert "filler_399" not in prompt.split("Symbols", 1)[-1] or len(prompt) < len(src)
    assert len(prompt) < len(src)


def test_auto_patch_rejects_syntax_error_without_writing(tmp_path, monkeypatch):
    src = _big_source()
    reply = "=== REPLACE: add ===\ndef add(a, b):\n    return a +\n=== END ===\n"
    res, _ = _run_auto_patch(tmp_path, monkeypatch, reply, src)
    assert not res.ok
    assert "SyntaxError" in res.detail and "big.py" in res.detail
    assert (tmp_path / "big.py").read_text(encoding="utf-8") == src


def test_new_file_never_flips_to_auto_patch(tmp_path, monkeypatch):
    project = Project("demo", root=tmp_path, direct=True, allow_globs=("new.py",),
                      auto_patch_min_bytes=4096)
    assert not project.is_auto_patch_target("new.py")
    (tmp_path / "new.py").write_text(_big_source(), encoding="utf-8")
    monkeypatch.setattr(stages, "_run_build_auto_patch",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("patched")))
    monkeypatch.setattr(stages, "call", lambda s, p, **kw: stages.LLMResult(
        text="=== FILE: new.py ===\ndef add(a, b):\n    return a + b\n",
        role="codegen", model="m", seconds=0.1))
    res = stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal",
                           _chunk("new.py"), project)
    assert res.ok and res.detail.startswith("wrote")


def test_read_only_spec_failure_is_not_debris(tmp_path):
    (tmp_path / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "test_spec.py").write_text(
        "from mod import f\n\n\ndef test_f():\n    assert f() == 2\n", encoding="utf-8")
    project = Project("demo", root=tmp_path, direct=True,
                      allow_globs=("mod.py", "test_spec.py"))
    project.read_only_tests = lambda: ["test_spec.py"]
    res = stages.run_validate(project, _chunk("mod.py"), Contract.from_dict({}),
                              owned=["mod.py"])
    assert not res.ok
    assert res.payload is None
