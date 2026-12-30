"""project-f/t45: a splice prompt in the build stage.

`project.splice_targets` (t44) names a module the caller wants edited one
function at a time. When the chunk's own module is one of those targets,
`run_build` must ask for ONLY the replacement function(s) -- never the whole
file -- and hand the reply to `project.write` untouched, so the caller's
`write_transform` does the actual splicing. A `SandboxViolation` raised by
that write is the chunk's failure text for the next loop, not an unhandled
exception. With no splice targets, behaviour is unchanged.

No model is loaded: every test stubs `stages.call`.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.sandbox import Project  # noqa: E402


def _chunk(module: str) -> SimpleNamespace:
    return SimpleNamespace(idx=1, name="c", spec="do the thing", acceptance="proves it",
                            module=module)


def _stub(monkeypatch, reply: str = "def f():\n    return 1\n"):
    seen: dict[str, object] = {}

    def fake_call(spec, prompt, **kw):
        seen["prompt"] = prompt
        seen["system"] = kw.get("system")
        return stages.LLMResult(text=reply, role="codegen", model="m", seconds=0.1)

    monkeypatch.setattr(stages, "call", fake_call)
    return seen


def test_no_splice_targets_prompt_is_unchanged(tmp_path, monkeypatch):
    """A project with no splice target for this module must build exactly as
    it did before this card: the whole-file prompt, nothing splice-shaped."""
    chunk = _chunk("router.py")

    plain = Project("demo", root=tmp_path / "a", direct=True, allow_globs=("router.py",))
    seen_plain = _stub(monkeypatch)
    stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal", chunk, plain)
    plain_prompt = seen_plain["prompt"]

    # A splice target exists in the project, but not for THIS chunk's module --
    # its mere presence must not change what an unrelated chunk is sent.
    with_other_target = Project(
        "demo2", root=tmp_path / "b", direct=True, allow_globs=("router.py",),
        splice_targets={"other.py": {"qualnames": ["g"], "context": "def g(): ..."}},
    )
    seen_other = _stub(monkeypatch)
    stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal", chunk, with_other_target)

    assert seen_other["prompt"] == plain_prompt
    assert "=== FILE:" in plain_prompt
    assert seen_other["system"] is stages.BUILD_SYSTEM


def test_splice_target_sends_only_context_and_asks_for_the_function(tmp_path, monkeypatch):
    chunk = _chunk("big.py")
    project = Project(
        "demo", root=tmp_path, direct=True, allow_globs=("big.py",),
        splice_targets={
            "big.py": {
                "qualnames": ["compute_fee"],
                "context": "def compute_fee(x):\n    ...\n\ndef other_public(y): ...",
            }
        },
    )
    seen = _stub(monkeypatch)
    stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal", chunk, project)

    prompt = seen["prompt"]
    assert "def compute_fee(x):" in prompt
    assert "other_public" in prompt
    assert "compute_fee" in prompt
    assert "=== FILE:" not in prompt
    assert seen["system"] == stages.SPLICE_SYSTEM


def test_splice_reply_goes_through_project_write_and_write_transform(tmp_path, monkeypatch):
    chunk = _chunk("big.py")
    project = Project(
        "demo", root=tmp_path, direct=True, allow_globs=("big.py",),
        splice_targets={"big.py": {"qualnames": ["f"], "context": "def f(): ..."}},
    )
    (project.root / "big.py").write_text("def f():\n    return 1\n\ndef g():\n    return 2\n",
                                          encoding="utf-8")

    seen_transform: dict[str, object] = {}

    def transform(rel_posix, content, original):
        seen_transform["rel_posix"] = rel_posix
        seen_transform["content"] = content
        seen_transform["original"] = original
        return "def f():\n    return 99\n\ndef g():\n    return 2\n"

    project.write_transform = transform
    _stub(monkeypatch, reply="def f():\n    return 99\n")

    result = stages.run_build(
        stages.StageSpec("build", "m", "codegen"), "goal", chunk, project,
    )

    assert result.ok
    assert result.files == ["big.py"]
    assert seen_transform["rel_posix"] == "big.py"
    assert seen_transform["content"] == "def f():\n    return 99\n"
    assert "def f():\n    return 1" in seen_transform["original"]
    assert (project.root / "big.py").read_text(encoding="utf-8") == (
        "def f():\n    return 99\n\ndef g():\n    return 2\n"
    )


def test_sandbox_violation_from_splice_write_becomes_failure_text(tmp_path, monkeypatch):
    chunk = _chunk("big.py")
    project = Project(
        "demo", root=tmp_path, direct=True, allow_globs=("big.py",),
        splice_targets={"big.py": {"qualnames": ["missing"], "context": "(none)"}},
    )

    def transform(rel_posix, content, original):
        raise ValueError("no function named 'missing' in big.py")

    project.write_transform = transform
    _stub(monkeypatch, reply="def missing():\n    return 1\n")

    result = stages.run_build(
        stages.StageSpec("build", "m", "codegen"), "goal", chunk, project,
    )

    assert not result.ok
    assert "no function named 'missing' in big.py" in result.detail
    assert not (project.root / "big.py").exists()


def test_empty_model_reply_is_a_build_failure_not_a_write(tmp_path, monkeypatch):
    chunk = _chunk("big.py")
    project = Project(
        "demo", root=tmp_path, direct=True, allow_globs=("big.py",),
        splice_targets={"big.py": {"qualnames": ["f"], "context": "def f(): ..."}},
    )
    _stub(monkeypatch, reply="")

    result = stages.run_build(
        stages.StageSpec("build", "m", "codegen"), "goal", chunk, project,
    )

    assert not result.ok
    assert not (project.root / "big.py").exists()
