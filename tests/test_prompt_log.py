#!/usr/bin/env python3
"""The prompt/result log -- the surface for tuning a stage.

Storing prompts is easy; storing them so they *answer a question* is the point.
Two columns carry that weight and both are tested here:

  outcome           a prompt is good or bad only relative to what happened next,
                    so calls are stamped sealed/blocked once the chunk resolves.
  reasoning_tokens  has twice explained a broken stage that looked merely slow --
                    gemma burning 3997/4000 at plan, deepseek 2496/2500 at review.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import engine as engine_mod  # noqa: E402
from llt import stages  # noqa: E402
from llt.config import Roster  # noqa: E402
from llt.inspect import format_call, format_call_list, format_stage_stats  # noqa: E402
from llt.llm import LLMResult, parse_usage  # noqa: E402
from llt.modelctl import ModelControl  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt.state import Store  # noqa: E402


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "s.db")


@pytest.fixture
def roster() -> Roster:
    return Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")


class TestUsageParsing:
    """local_llm reports token economics on stderr; reading it there means the loop
    knows its own costs without a second trip to the telemetry DB."""

    def test_normal_call_reports_content_so_reasoning_is_added_back(self):
        """On the success line `76out` is CONTENT only. Reading it as the total makes
        reasoning exceed output and flags a healthy call as a runaway."""
        line = ("[local_llm] role=reason model=deepseek saved~303 Opus tokens; "
                "local 303in/76out, reasoning 307 discarded, 51382ms")
        assert parse_usage(line) == (303, 383, 307)

    def test_the_runaway_shape(self):
        """The exact line run 2 produced twice."""
        line = ("[local_llm] role=reason model=x NO CONTENT returned - saved~0 Opus "
                "tokens; local 317in/4000out (reasoning 3997), 126707ms")
        assert parse_usage(line) == (317, 4000, 3997)

    def test_non_reasoning_model(self):
        line = "[local_llm] role=codegen model=qwen saved~398 Opus tokens; local 398in/380out, 10408ms"
        assert parse_usage(line) == (398, 380, 0)

    def test_absent_usage_is_zeros_not_a_crash(self):
        assert parse_usage("") == (0, 0, 0)
        assert parse_usage("something unexpected") == (0, 0, 0)


class TestRunawayDetection:
    def test_a_healthy_call_is_not_a_runaway(self):
        """Run 2's typical good review: 76 content tokens after 307 of thinking."""
        r = LLMResult("answer", "reason", "m", 51.0,
                      output_tokens=383, reasoning_tokens=307)
        assert not r.hit_ceiling
        assert r.content_tokens == 76

    def test_all_budget_spent_thinking_is_a_runaway(self):
        r = LLMResult("", "reason", "m", 558.0, output_tokens=2500,
                      reasoning_tokens=2496, no_content=True)
        assert r.hit_ceiling
        assert r.content_tokens == 0, "stray tokens after a runaway are not an answer"

    def test_stray_tokens_do_not_disguise_a_runaway(self):
        """2500 generated, 2496 reasoning -- the 4-token gap is not an answer, and
        arithmetic alone would miss it. The explicit marker is authoritative."""
        assert LLMResult("", "r", "m", 1.0, output_tokens=2500,
                         reasoning_tokens=2496, no_content=True).hit_ceiling

    def test_content_and_share_split_the_budget(self):
        r = LLMResult("x", "reason", "m", 1.0, output_tokens=1000, reasoning_tokens=800)
        assert r.content_tokens == 200
        assert r.reasoning_share == pytest.approx(0.8)

    def test_no_usage_reported_is_never_a_runaway(self):
        """Absent telemetry must not be mistaken for a failure."""
        assert not LLMResult("answer", "r", "m", 1.0).hit_ceiling


class TestCallLog:
    def test_a_call_round_trips_verbatim(self, store):
        rid = store.create_run("g", "p", "best_per_stage")
        prompt = "line one\nline two\n" * 50
        store.log_call(rid, "build", prompt=prompt, output="result",
                       role="codegen", model="qwen", seconds=10.4,
                       prompt_tokens=900, output_tokens=450)
        row = store.last_call("build")
        assert row["prompt"] == prompt, "prompts must be stored whole, not truncated"
        assert row["output"] == "result"
        assert row["prompt_tokens"] == 900

    def test_last_call_filters_by_stage(self, store):
        rid = store.create_run("g", "p", "x")
        store.log_call(rid, "build", prompt="b", output="1")
        store.log_call(rid, "review", prompt="r", output="2")
        assert store.last_call("build")["prompt"] == "b"
        assert store.last_call("review")["prompt"] == "r"
        assert store.last_call()["prompt"] == "r", "unfiltered means most recent"

    def test_outcome_is_stamped_when_the_chunk_resolves(self, store):
        rid = store.create_run("g", "p", "x")
        c = store.add_chunks(rid, [{"name": "c", "module": "m.py", "spec": ""}])[0]
        store.log_call(rid, "build", prompt="p", output="o", chunk_id=c.id)
        store.log_call(rid, "review", prompt="p", output="o", chunk_id=c.id)
        assert store.last_call("build")["outcome"] == ""

        store.set_call_outcome(c.id, "sealed")
        assert store.last_call("build")["outcome"] == "sealed"
        assert store.last_call("review")["outcome"] == "sealed"

    def test_an_existing_outcome_is_not_overwritten(self, store):
        rid = store.create_run("g", "p", "x")
        c = store.add_chunks(rid, [{"name": "c", "module": "m.py", "spec": ""}])[0]
        store.log_call(rid, "build", prompt="p", output="o", chunk_id=c.id)
        store.set_call_outcome(c.id, "sealed")
        store.set_call_outcome(c.id, "blocked")
        assert store.last_call("build")["outcome"] == "sealed"

    def test_calls_can_be_filtered_by_outcome(self, store):
        rid = store.create_run("g", "p", "x")
        cs = store.add_chunks(rid, [
            {"name": "a", "module": "a.py", "spec": ""},
            {"name": "b", "module": "b.py", "spec": ""},
        ])
        store.log_call(rid, "build", prompt="good", output="o", chunk_id=cs[0].id)
        store.log_call(rid, "build", prompt="bad", output="o", chunk_id=cs[1].id)
        store.set_call_outcome(cs[0].id, "sealed")
        store.set_call_outcome(cs[1].id, "blocked")

        assert [r["prompt"] for r in store.calls(outcome="sealed")] == ["good"]
        assert [r["prompt"] for r in store.calls(outcome="blocked")] == ["bad"]

    def test_stage_stats_counts_runaways(self, store):
        rid = store.create_run("g", "p", "x")
        store.log_call(rid, "review", prompt="p", output="ok", seconds=51,
                       output_tokens=76, reasoning_tokens=30)
        store.log_call(rid, "review", prompt="p", output="", seconds=558,
                       output_tokens=2500, reasoning_tokens=2496, no_content=True)
        row = next(r for r in store.stage_stats() if r["stage"] == "review")
        assert row["n"] == 2
        assert row["runaways"] == 1, "a call that was all thinking must be counted"
        assert row["max_s"] == 558


class TestFormatting:
    def test_a_runaway_is_called_out_in_the_rendering(self, store):
        rid = store.create_run("g", "p", "x")
        store.log_call(rid, "review", prompt="p", output="", seconds=558,
                       model="deepseek", output_tokens=2500, reasoning_tokens=2496,
                       no_content=True)
        text = format_call(store.last_call("review"))
        assert "RUNAWAY" in text
        assert "2496 reasoning" in text

    def test_long_prompts_are_clipped_unless_full(self, store):
        rid = store.create_run("g", "p", "x")
        store.log_call(rid, "build", prompt="\n".join(f"line {i}" for i in range(400)),
                       output="short")
        row = store.last_call("build")
        assert "elided" in format_call(row, full=False)
        assert "elided" not in format_call(row, full=True)
        assert "line 399" in format_call(row, full=True)

    def test_stats_table_renders_with_no_calls(self, store):
        assert "no calls" in format_stage_stats(store)

    def test_call_list_renders(self, store):
        rid = store.create_run("g", "p", "x")
        store.log_call(rid, "build", prompt="p", output="o", seconds=10, prompt_tokens=900)
        assert "build" in format_call_list(store.calls())


class TestEngineWiring:
    """The loop must actually populate the log; a logging layer nothing calls is
    worse than none, because it looks like coverage."""

    def _engine(self, tmp_path, monkeypatch, roster):
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        store = Store(tmp_path / "state.db")
        eng = engine_mod.Engine(roster=roster, store=store,
                                modelctl=ModelControl(roster, lms_bin=""))
        monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _zero())
        return eng

    def test_prompts_and_outcomes_are_recorded_through_a_run(
        self, tmp_path, monkeypatch, roster
    ):
        def fake(stage, ok, prompt, out, reasoning=0, output_tokens=0):
            return stages.StageResult(
                stage=stage, ok=ok, detail="d", seconds=1.0, model="m",
                prompt=prompt,
                raw=LLMResult(out, "role", "m", 1.0,
                              output_tokens=output_tokens, reasoning_tokens=reasoning),
            )

        monkeypatch.setattr(stages, "run_research",
                            lambda *a, **k: fake("research", True, "RESEARCH PROMPT", "notes"))
        monkeypatch.setattr(stages, "run_build",
                            lambda *a, **k: fake("build", True, "BUILD PROMPT", "code"))
        monkeypatch.setattr(stages, "run_validate",
                            lambda *a, **k: stages.StageResult("validate", True, "1 passed", 0.5))
        monkeypatch.setattr(stages, "run_review",
                            lambda *a, **k: fake("review", True, "REVIEW PROMPT", "finding",
                                                 reasoning=300, output_tokens=400))

        # This test is about the AUDIT path -- review running on a chunk that
        # passed -- so it asks for it explicitly. review_on_pass defaults to false
        # since run 4, where the audit added nothing and then timed out.
        roster = Roster({**roster._data, "review_on_pass": True})
        eng = self._engine(tmp_path, monkeypatch, roster)

        async def go():
            rid = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id, eng.status.goal = rid, "g"
            eng.project = Project("demo", root=tmp_path / "ws")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(rid, [{"name": "c1", "module": "x.py",
                                        "spec": "s", "acceptance": "a"}])
            await eng.start_loop()
            return rid

        rid = asyncio.run(go())

        assert eng.store.last_call("build")["prompt"] == "BUILD PROMPT"
        assert eng.store.last_call("research")["prompt"] == "RESEARCH PROMPT"
        review = eng.store.last_call("review")
        assert review["reasoning_tokens"] == 300

        # every call for that chunk carries the verdict
        for row in eng.store.calls(run_id=rid):
            assert row["outcome"] == "sealed", f"{row['stage']} not stamped"

    def test_validate_logs_no_call_because_it_has_no_prompt(
        self, tmp_path, monkeypatch, roster
    ):
        eng = self._engine(tmp_path, monkeypatch, roster)
        rid = eng.store.create_run("g", "demo", roster.policy)
        eng._record_call(rid, stages.StageResult("validate", True, "1 passed", 0.5))
        assert eng.store.calls(stage="validate") == []


async def _zero() -> float:
    return 0.0
