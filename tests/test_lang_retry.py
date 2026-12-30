import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt.config import Contract  # noqa: E402
from llt.lang import get_profile  # noqa: E402
from llt.progress import parse_pytest, parse_score, rules_for_failure  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt import stages  # noqa: E402


DOTNET = (
    "  Failed CalcTests.TwiceTest [4 ms]\n"
    "Failed! - Failed: 1, Passed: 5, Skipped: 0, Total: 6\n"
)
TAP = "not ok 2 - double edge\n# pass 3\n# fail 1\n"
REFERENCES = [("contract.md", "- R1: `Twice` must double.\n- R2: `double` rejects negatives.\n")]


def test_parse_score_dispatches_by_profile_and_web_falls_back_to_pytest():
    assert parse_score(DOTNET, "csharp").failing == ("CalcTests.TwiceTest",)
    assert parse_score(TAP, "web").failing == ("double edge",)
    assert parse_score("1 failed, 2 passed", "web") == parse_pytest("1 failed, 2 passed")
    assert parse_score("1 failed, 2 passed") == parse_pytest("1 failed, 2 passed")


def test_rules_for_failure_extracts_dotnet_and_web_names():
    csharp = rules_for_failure(DOTNET, REFERENCES, profile_name="csharp")
    web = rules_for_failure(TAP, REFERENCES, profile_name="web")
    assert "- R1:" in csharp and "- R2:" not in csharp
    assert "- R2:" in web and "- R1:" not in web


def test_contract_python_text_is_unchanged_by_explicit_profile():
    contract = Contract()
    assert contract.feasibility_text("python") == contract.feasibility_text()
    assert contract.rules_text(profile_name="python") == contract.rules_text()


def test_contract_csharp_text_uses_dotnet_vocabulary_only():
    contract = Contract()
    feasibility = contract.feasibility_text("csharp")
    rules = contract.rules_text(profile_name="csharp")
    assert ".NET SDK" in feasibility and "NuGet installs" in feasibility
    assert 'throw new NotImplementedException("reason")' in feasibility
    assert ".NET SDK only" in rules
    assert "No NuGet installs" in rules
    assert 'throw new NotImplementedException("reason")' in rules


def test_contract_web_text_uses_node_vocabulary_only():
    contract = Contract()
    feasibility = contract.feasibility_text("web")
    rules = contract.rules_text(profile_name="web")
    assert "Node/browser built-ins" in feasibility
    assert "npm or CDN" in feasibility
    assert 'throw new Error("reason")' in feasibility
    assert "Node/browser built-ins only" in rules
    assert "No npm packages or CDN dependencies" in rules
    assert 'throw new Error("reason")' in rules


class _RecordingBackend:
    def __init__(self, text: str = "no blocking findings"):
        self.text = text
        self.calls = []

    def call(self, spec, prompt, **kwargs):
        self.calls.append((spec, prompt, kwargs))
        return stages.LLMResult(text=self.text, seconds=0.01, model="fake", role="test")


def _chunk(module: str):
    return type("Chunk", (), {
        "name": "language prompt", "module": module, "spec": "implement it",
        "acceptance": "tests prove it", "idx": 0,
    })()


def test_is_unactionable_recognizes_non_python_paths():
    assert stages.is_unactionable("failure in src/Calc.cs", {"src/Other.cs"})
    assert stages.is_unactionable("failure in app/ui.js", {"src/other.js"})
    assert not stages.is_unactionable("failure in src/Calc.cs", {"src/Calc.cs"})
    assert not stages.is_unactionable("failure in app/ui.mjs", {"app/ui.mjs"})


def test_non_python_failures_are_self_explanatory():
    assert stages.is_self_explanatory("csharp structural check failed: leaked token")
    assert stages.is_self_explanatory("Program.cs(3,1): error CS0103: missing name")
    assert stages.is_self_explanatory("web structural check failed: bad braces")
    assert stages.is_self_explanatory("dotnet test collected no tests")
    assert stages.is_self_explanatory("node --test collected no tests")


def test_non_python_review_uses_profile_heading_and_rules(tmp_path):
    project = Project(
        "review", root=tmp_path, direct=True, allow_globs=("src/Calc.cs",),
        profile=get_profile("csharp"),
    )
    backend = _RecordingBackend()
    validation = stages.StageResult("validate", False, "CS0103")

    result = stages.run_review(
        stages.StageSpec("review", "fake", "test"), _chunk("src/Calc.cs"),
        project, validation, backend=backend,
    )

    assert result.ok
    prompt = backend.calls[0][1]
    assert "CSHARP project" in prompt
    assert "Python project" not in prompt
    assert ".NET SDK only" in prompt
    assert "No NuGet installs" in prompt


def test_non_python_build_uses_profile_rules_and_wording(tmp_path):
    project = Project(
        "build", root=tmp_path, direct=True, allow_globs=("src/App.js",),
        profile=get_profile("web"),
    )
    backend = _RecordingBackend("=== FILE: src/App.js ===\nexport const x = 1;\n=== END ===")

    result = stages.run_build(
        stages.StageSpec("build", "fake", "test"), "build web app",
        _chunk("src/App.js"), project, backend=backend,
    )

    assert result.ok, result.detail
    prompt = backend.calls[0][1]
    assert "complete contents of ONE WEB file" in prompt
    assert "Node/browser built-ins only" in prompt
    assert "No npm packages or CDN dependencies" in prompt


def test_engine_uses_non_python_scores_for_best_draft_and_stuck(tmp_path, monkeypatch):
    from llt import engine as engine_mod
    from llt.config import Roster
    from llt.modelctl import ModelControl
    from llt.state import Store

    monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
    roster = Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")
    roster.max_build_attempts = 5
    roster.stuck_after_builds = 3
    roster.review_on_pass = False
    engine = engine_mod.Engine(
        roster=roster,
        store=Store(tmp_path / "state.db"),
        modelctl=ModelControl(roster, lms_bin=""),
    )
    class _FakeModelControl:
        async def ensure_model(self, *args, **kwargs):
            return 0.0

    monkeypatch.setattr(engine, "_ensure_model", _FakeModelControl().ensure_model)
    monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
    monkeypatch.setattr(stages, "run_research", lambda *a, **k:
                        stages.StageResult("research", True, "notes"))

    cases = (
        ("csharp", "CalcTests.cs", "x1.cs",
         "  Failed CalcTests.SubTest [4 ms]\nFailed! - Failed: 1, Passed: 4, Skipped: 0, Total: 5\n",
         "CalcTests.SubTest"),
        ("web", "app.test.js", "x1.js",
         "not ok 2 - CalcTests.SubTest\n# pass 4\n# fail 1\n",
         "CalcTests.SubTest"),
    )
    for index, (profile_name, test_file, module, output, failing) in enumerate(cases):
        case_root = tmp_path / profile_name
        project = Project("demo", root=case_root, profile=get_profile(profile_name))
        attempts = {"count": 0}

        def build(spec, goal, chunk, project, research, failure, diagnosis, *a, **k):
            attempts["count"] += 1
            project.write(module, f"VERSION = {attempts['count']}\n")
            return stages.StageResult("build", True, "wrote", files=[module])

        def validate(*a, **k):
            return stages.StageResult("validate", False, output)

        def review(*a, **k):
            return stages.StageResult("review", True, "keep fixing")

        monkeypatch.setattr(stages, "run_build", build)
        monkeypatch.setattr(stages, "run_validate", validate)
        monkeypatch.setattr(stages, "run_review", review)
        monkeypatch.setattr(stages, "is_self_explanatory", lambda detail: False)
        events = []
        engine.subscribe(events.append)

        async def drive():
            run_id = engine.store.create_run("g", f"demo-{index}", roster.policy)
            engine.status.run_id, engine.status.goal = run_id, "g"
            engine.project = project
            engine.log_dir = tmp_path / f"logs-{profile_name}"
            engine.store.add_chunks(run_id, [{
                "name": "c1", "module": module, "spec": "s", "acceptance": "a",
            }])
            engine.status.chunk_total = 1
            await engine.start_loop()

        import asyncio
        asyncio.run(drive())

        blocked = [event for event in events if event["kind"] == "chunk_blocked"][0]
        assert blocked["attempts"] == 3
        assert blocked["best_draft"] is not None
        assert blocked["best_draft"]["passed"] == 4
        assert blocked["best_draft"]["failing"] == [failing]
        assert any(event["kind"] == "stuck" for event in events)
        assert not (case_root / test_file).exists()
