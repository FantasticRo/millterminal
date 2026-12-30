#!/usr/bin/env python3
"""The model-call seam: `ModelBackend`, and that the default path is unchanged.

Bit (a Hermes Bot Mode profile) will eventually answer these calls instead of
`local_llm.py`. This is the card that makes that possible without touching a
single prompt, retry, gate or seal decision: every stage hands its spec and
prompt to a `backend` object instead of calling `llm.call` by name, and when no
backend is supplied the behaviour must be byte-for-byte what it is today.

That "byte-for-byte" claim is checked with the SAME technique the rest of this
suite already uses to fake a model's answer -- `monkeypatch.setattr(stages,
"call", ...)` -- not a new one. `stages.call` IS `llm.call` unless a test has
replaced it, and `LocalHelperBackend` (this card) is deliberately written to
resolve `stages.call` at call time rather than capture it once, so every one of
the ~20 existing tests that already patch it keeps working unmodified.
"""

from __future__ import annotations

import asyncio
import inspect
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import engine as engine_mod  # noqa: E402
from llt import stages  # noqa: E402
from llt.backend import DEFAULT_BACKEND, LocalHelperBackend, ModelBackend  # noqa: E402
from llt.config import Contract, Roster  # noqa: E402
from llt.llm import LLMResult  # noqa: E402
from llt.modelctl import ModelControl  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt.state import Store  # noqa: E402

ROSTER_PATH = Path(__file__).resolve().parent / "fixtures" / "roster.json"


def _chunk(module="m.py"):
    return type("C", (), {"idx": 1, "module": module, "name": "n",
                          "spec": "s", "acceptance": "a"})()


class RecordingBackend:
    """A fake `ModelBackend`: records every call and answers deterministically."""

    def __init__(self, answers: dict[str, str]):
        self.answers = answers
        self.calls: list[dict] = []

    def call(self, spec, prompt, *, want_json=False, system=None, log_dir=None):
        self.calls.append(dict(
            spec=spec, prompt=prompt, want_json=want_json, system=system, log_dir=log_dir,
        ))
        return LLMResult(text=self.answers.get(spec.name, ""), role=spec.role or "",
                         model=spec.model or "", seconds=0.01)


@pytest.fixture
def roster() -> Roster:
    return Roster.load(ROSTER_PATH)


@pytest.fixture
def project(tmp_path) -> Project:
    return Project("demo", root=tmp_path / "workspace")


# ------------------------------------------------------------------------
# Each stage function hands the injected backend the Roster's own StageSpec
# and today's want_json/system values -- nothing rebuilt, nothing defaulted.
# ------------------------------------------------------------------------

class TestStageFunctionsUseTheInjectedBackend:
    def test_plan_calls_the_backend_with_want_json(self, roster):
        spec = roster.stage("plan")
        fake = RecordingBackend(
            {"plan": '[{"name": "c", "module": "m.py", "spec": "s", "acceptance": "a"}]'}
        )
        r = stages.run_plan(spec, "goal", None, Contract(), True, None, None, False,
                            backend=fake)
        assert r.ok, r.detail
        assert len(fake.calls) == 1
        call = fake.calls[0]
        assert call["spec"] is spec
        assert call["want_json"] is True
        assert call["system"] is None

    def test_research_calls_the_backend(self, roster, project):
        spec = roster.stage("research")
        fake = RecordingBackend({"research": "notes"})
        r = stages.run_research(spec, "goal", _chunk(), project, backend=fake)
        assert r.ok, r.detail
        call = fake.calls[0]
        assert call["spec"] is spec
        assert call["want_json"] is False
        assert call["system"] is None

    def test_build_calls_the_backend_with_the_build_system_prompt(self, roster, project):
        spec = roster.stage("build")
        fake = RecordingBackend({"build": (
            "=== FILE: m.py ===\nVALUE = 1\n"
            "=== FILE: tests/test_m.py ===\n"
            "def test_x():\n    assert True\n=== END ==="
        )})
        r = stages.run_build(spec, "goal", _chunk(), project, backend=fake)
        assert r.ok, r.detail
        call = fake.calls[0]
        assert call["spec"] is spec
        assert call["want_json"] is False
        assert call["system"] == stages.BUILD_SYSTEM

    def test_review_calls_the_backend(self, roster, project):
        spec = roster.stage("review")
        fake = RecordingBackend({"review": "looks fine"})
        v = stages.StageResult("validate", True, "1 passed", 0.1)
        r = stages.run_review(spec, _chunk(), project, v, backend=fake)
        assert r.ok, r.detail
        call = fake.calls[0]
        assert call["spec"] is spec
        assert call["want_json"] is False
        assert call["system"] is None

    def test_validate_and_preflight_take_no_backend_parameter(self):
        """Deterministic stages never consult a model -- there is no seam to test
        because there is no call to make."""
        assert "backend" not in inspect.signature(stages.run_validate).parameters
        assert "backend" not in inspect.signature(stages.run_preflight).parameters


# ------------------------------------------------------------------------
# With no backend supplied, the call must still land exactly where it does
# today: `stages.call` (which is `llm.call` unless a test replaced it).
# ------------------------------------------------------------------------

class TestDefaultBackendMatchesTodaysDirectCall:
    def test_plan_without_a_backend_still_reaches_llm_call_unchanged(self, monkeypatch, roster):
        seen = {}

        def capture(spec, prompt, **k):
            seen["args"] = (spec, prompt, k)
            return LLMResult(text="[]", seconds=1.0, model="m", role="extract")

        monkeypatch.setattr(stages, "call", capture)
        spec = roster.stage("plan")
        stages.run_plan(spec, "goal", None, Contract(), True, None, None, False)

        got_spec, got_prompt, got_kwargs = seen["args"]
        assert got_spec is spec
        assert got_kwargs == {"want_json": True, "system": None, "log_dir": None}

    def test_research_without_a_backend_still_reaches_llm_call_unchanged(
        self, monkeypatch, roster, project
    ):
        seen = {}

        def capture(spec, prompt, **k):
            seen["args"] = (spec, prompt, k)
            return LLMResult(text="notes", seconds=1.0, model="m", role="reason")

        monkeypatch.setattr(stages, "call", capture)
        spec = roster.stage("research")
        stages.run_research(spec, "goal", _chunk(), project)

        got_spec, got_prompt, got_kwargs = seen["args"]
        assert got_spec is spec
        assert got_kwargs == {"want_json": False, "system": None, "log_dir": None}

    def test_build_without_a_backend_still_sends_the_build_system_prompt(
        self, monkeypatch, roster, project
    ):
        seen = {}

        def capture(spec, prompt, **k):
            seen["args"] = (spec, prompt, k)
            return LLMResult(
                text="=== FILE: m.py ===\nVALUE = 1\n"
                     "=== FILE: tests/test_m.py ===\ndef test_x():\n    assert True\n=== END ===",
                seconds=1.0, model="m", role="codegen",
            )

        monkeypatch.setattr(stages, "call", capture)
        spec = roster.stage("build")
        r = stages.run_build(spec, "goal", _chunk(), project)
        assert r.ok, r.detail

        got_spec, got_prompt, got_kwargs = seen["args"]
        assert got_spec is spec
        assert got_kwargs["want_json"] is False
        assert got_kwargs["system"] == stages.BUILD_SYSTEM
        assert got_kwargs["log_dir"] is None
        assert "=== END ===" in got_kwargs.get("extra_stops", ())

    def test_review_without_a_backend_still_reaches_llm_call_unchanged(
        self, monkeypatch, roster, project
    ):
        seen = {}

        def capture(spec, prompt, **k):
            seen["args"] = (spec, prompt, k)
            return LLMResult(text="fine", seconds=1.0, model="m", role="reason")

        monkeypatch.setattr(stages, "call", capture)
        spec = roster.stage("review")
        v = stages.StageResult("validate", True, "1 passed", 0.1)
        stages.run_review(spec, _chunk(), project, v)

        got_spec, got_prompt, got_kwargs = seen["args"]
        assert got_spec is spec
        assert got_kwargs == {"want_json": False, "system": None, "log_dir": None}

    def test_local_helper_backend_itself_resolves_stages_call_at_call_time(
        self, monkeypatch, roster
    ):
        """Direct unit test of the default backend: it must not capture `llm.call`
        once at import time -- that would make it deaf to every test in this suite
        that fakes an answer by patching `stages.call`."""
        seen = {}

        def capture(spec, prompt, **k):
            seen["args"] = (spec, prompt, k)
            return LLMResult(text="x", seconds=1.0, model="m", role="codegen")

        monkeypatch.setattr(stages, "call", capture)
        spec = roster.stage("build")
        backend = LocalHelperBackend()
        result = backend.call(spec, "prompt", want_json=True, system="sys", log_dir=Path("/tmp/x"))

        assert result.text == "x"
        assert seen["args"] == (spec, "prompt",
                                {"want_json": True, "system": "sys", "log_dir": Path("/tmp/x")})

    def test_default_backend_is_a_local_helper_backend(self):
        assert isinstance(DEFAULT_BACKEND, LocalHelperBackend)


# ------------------------------------------------------------------------
# Engine: backend=None means DEFAULT_BACKEND, and self.backend (whatever it
# is, including None) is threaded to every stage call unchanged.
# ------------------------------------------------------------------------

class TestEngineThreadsItsBackendToEveryStageCall:
    def _engine(self, tmp_path, monkeypatch, roster, backend):
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        store = Store(tmp_path / "state.db")
        eng = engine_mod.Engine(
            roster=roster, store=store, modelctl=ModelControl(roster, lms_bin=""),
            backend=backend,
        )
        monkeypatch.setattr(eng, "_ensure_model", AsyncMock(return_value=0.0))
        return eng

    def test_engine_without_a_backend_stores_none(self, tmp_path, monkeypatch, roster):
        eng = self._engine(tmp_path, monkeypatch, roster, None)
        assert eng.backend is None

    @pytest.mark.parametrize("backend", [None, object()])
    def test_plan_call_carries_self_backend(self, tmp_path, monkeypatch, roster, backend):
        seen = {}

        def fake_run_plan(*a, **k):
            seen["backend"] = k.get("backend")
            return stages.StageResult(
                "plan", True, "1 chunks", 0.1, "m",
                payload=[{"name": "c", "module": "x.py", "spec": "s", "acceptance": "a"}],
            )

        monkeypatch.setattr(stages, "run_plan", fake_run_plan)
        eng = self._engine(tmp_path, monkeypatch, roster, backend)

        asyncio.run(eng.start("goal", project=Project("demo", root=tmp_path / "ws")))

        assert "backend" in seen, "run_plan must be called with an explicit backend= kwarg"
        assert seen["backend"] is backend

    @pytest.mark.parametrize("backend", [None, object()])
    def test_research_build_and_review_all_carry_self_backend(
        self, tmp_path, monkeypatch, roster, backend
    ):
        seen = {}

        def fake(stage, **extra):
            def _fn(*a, **k):
                seen[stage] = k.get("backend")
                return stages.StageResult(stage, True, "ok", 0.1, "m", **extra)
            return _fn

        monkeypatch.setattr(stages, "run_research", fake("research", payload="notes"))
        monkeypatch.setattr(stages, "run_build", fake("build", files=["x.py"]))
        monkeypatch.setattr(
            stages, "run_validate",
            lambda *a, **k: stages.StageResult("validate", True, "1 passed", 0.1),
        )
        monkeypatch.setattr(stages, "run_review", fake("review", payload="fine"))

        # review_on_pass defaults false; force it on so the review call site is
        # also exercised on this (passing) chunk, not just the build/research ones.
        roster = Roster({**roster._data, "review_on_pass": True})
        eng = self._engine(tmp_path, monkeypatch, roster, backend)

        async def go():
            rid = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id, eng.status.goal = rid, "g"
            eng.project = Project("demo", root=tmp_path / "ws")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(
                rid, [{"name": "c1", "module": "x.py", "spec": "s", "acceptance": "a"}]
            )
            await eng.start_loop()

        asyncio.run(go())

        assert seen["research"] is backend
        assert seen["build"] is backend
        assert seen["review"] is backend

    def test_validate_is_never_given_a_backend_kwarg(self, tmp_path, monkeypatch, roster):
        seen = {}

        def fake_validate(*a, **k):
            seen["kwargs"] = k
            return stages.StageResult("validate", True, "1 passed", 0.1)

        monkeypatch.setattr(
            stages, "run_research",
            lambda *a, **k: stages.StageResult("research", True, "ok", 0.1, "m", payload="notes"),
        )
        monkeypatch.setattr(
            stages, "run_build",
            lambda *a, **k: stages.StageResult("build", True, "ok", 0.1, "m", files=["x.py"]),
        )
        monkeypatch.setattr(stages, "run_validate", fake_validate)
        monkeypatch.setattr(
            stages, "run_review",
            lambda *a, **k: stages.StageResult("review", True, "ok", 0.1, "m", payload="fine"),
        )

        eng = self._engine(tmp_path, monkeypatch, roster, object())

        async def go():
            rid = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id, eng.status.goal = rid, "g"
            eng.project = Project("demo", root=tmp_path / "ws")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(
                rid, [{"name": "c1", "module": "x.py", "spec": "s", "acceptance": "a"}]
            )
            await eng.start_loop()

        asyncio.run(go())

        assert "backend" not in seen["kwargs"]
