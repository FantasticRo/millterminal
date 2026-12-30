"""t14: a C# chunk with passing tests is patched surgically at temperature 0.2 on retry."""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.lang_csharp import CSHARP_PROFILE  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from test_best_draft_and_stuck import _drive, _engine, _res, roster  # noqa: E402,F401

MODULE = "ProtocolArgumentParser.cs"
# 5 of 8 pass: the shape the retry policy reads as a draft worth patching.
DOTNET_FAIL = (
    "dotnet test exited 1:\n"
    "  Failed Split_Empty [5 ms]\n"
    "Failed!  - Failed: 3, Passed: 5, Skipped: 0, Total: 8"
)


def test_csharp_partial_pass_restores_best_draft_and_patches_at_low_temp(
        tmp_path, monkeypatch, roster):
    eng = _engine(tmp_path, monkeypatch, roster)
    hot = dataclasses.replace(roster.stage("build"), temperature=0.9)
    orig = roster.stage
    roster.stage = lambda name: hot if name == "build" else orig(name)
    roster.max_build_attempts = 2

    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / MODULE).write_text("class ProtocolArgumentParser { }\n" * 4, encoding="utf-8")
    project = Project("demo", root=ws, direct=True, allow_globs=[MODULE],
                      profile=CSHARP_PROFILE, auto_patch_min_bytes=10)

    calls = []
    state = {"n": 0}

    def build(spec, goal, chunk, proj, *a, **k):
        state["n"] += 1
        calls.append({
            "temp": spec.temperature,
            "disk": proj.read(MODULE),
            "patch_module": getattr(proj, "_retry_patch_module", None),
        })
        proj.write(MODULE, f"// draft {state['n']}\nclass ProtocolArgumentParser {{ }}\n")
        return _res("build", True, "wrote", files=[MODULE])

    monkeypatch.setattr(stages, "run_build", build)
    monkeypatch.setattr(stages, "run_validate",
                        lambda *a, **k: _res("validate", False, DOTNET_FAIL))
    monkeypatch.setattr(stages, "run_review",
                        lambda *a, **k: _res("review", True, "fix it"))
    monkeypatch.setattr(stages, "is_self_explanatory", lambda d: False)

    _drive_cs(eng, roster, tmp_path, project)

    assert len(calls) == 2
    assert calls[0]["patch_module"] is None
    assert calls[0]["temp"] == 0.9
    # Attempt 2 starts from attempt 1's 5/8 draft, patched, not regenerated hot.
    assert calls[1]["disk"] == "// draft 1\nclass ProtocolArgumentParser { }\n"
    assert calls[1]["patch_module"] == MODULE
    assert calls[1]["temp"] == 0.2
    # The override is cleared once the build returns.
    assert getattr(project, "_retry_patch_module", None) is None


def _drive_cs(eng, roster, tmp_path, project):
    import asyncio

    async def go():
        run_id = eng.store.create_run("g", "demo", roster.policy)
        eng.status.run_id, eng.status.goal = run_id, "g"
        eng.project = project
        eng.log_dir = tmp_path / "logs"
        eng.store.add_chunks(run_id, [
            {"name": "c1", "module": MODULE, "spec": "s", "acceptance": "a"}])
        eng.status.chunk_total = 1
        await eng.start_loop()

    asyncio.run(go())
