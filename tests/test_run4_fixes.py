#!/usr/bin/env python3
"""Pins for what run 4 exposed.

Run 4 is the run that should not have been possible to misread. It executed
pre-change code from a long-lived process, so every symptom pointed at the models
while the real cause was that none of the fixes were loaded. And underneath that it
found a genuine defect: a chunk whose tests PASSED was destroyed by the optional
audit that ran afterwards.

Two classes of test here:
  * work already validated can never be lost, whatever a model does next;
  * a run can tell you it is running stale code, instead of leaving it to forensics.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import config as config_mod  # noqa: E402
from llt import engine as engine_mod  # noqa: E402
from llt import stages  # noqa: E402
from llt.config import Roster, stale_sources  # noqa: E402
from llt.llm import LocalLLMError  # noqa: E402
from llt.modelctl import ModelControl  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt.state import Store  # noqa: E402

ROSTER_PATH = Path(__file__).resolve().parent / "fixtures" / "roster.json"


@pytest.fixture
def roster() -> Roster:
    return Roster.load(ROSTER_PATH)


def _fake(stage, ok, detail="", files=None):
    return stages.StageResult(
        stage=stage, ok=ok, detail=detail, seconds=0.01, model="fake",
        files=files or [], payload=detail,
    )


async def _zero() -> float:
    return 0.0


class _Harness:
    """The smallest real engine that still runs the loop."""

    def __init__(self, tmp_path, monkeypatch, roster):
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
        self.events: list[dict] = []
        self.store = Store(tmp_path / "state.db")
        self.eng = engine_mod.Engine(
            roster=roster, store=self.store,
            modelctl=ModelControl(roster, lms_bin=""),
            listener=self.events.append,
        )
        monkeypatch.setattr(self.eng, "_ensure_model", lambda *a, **k: _zero())
        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake("research", True))
        self.tmp_path = tmp_path
        self.roster = roster

    def run(self, chunks=1):
        async def go():
            rid = self.store.create_run("g", "demo", self.roster.policy)
            self.eng.status.run_id, self.eng.status.goal = rid, "g"
            self.eng.project = Project("demo", root=self.tmp_path / "workspace")
            self.eng.log_dir = self.tmp_path / "logs"
            self.store.add_chunks(rid, [
                {"name": f"c{i}", "module": f"x{i}.py", "spec": "s", "acceptance": "a"}
                for i in range(1, chunks + 1)
            ])
            self.eng.status.chunk_total = chunks
            await self.eng.start_loop()
            return rid

        return asyncio.run(go())

    def kinds(self, kind):
        return [e for e in self.events if e.get("kind") == kind]


# ---------------------------------------------------------------------------
# validated work is never lost
# ---------------------------------------------------------------------------

class TestAValidatedChunkSurvivesAnything:
    def _passing_build(self, project_writes=True):
        def fake_build(spec, goal, chunk, project, *a, **k):
            project.write(chunk.module, "def f():\n    return 1\n")
            return _fake("build", True, "wrote", files=[chunk.module])
        return fake_build

    def test_a_timing_out_audit_cannot_unseal_a_passing_chunk(
        self, tmp_path, monkeypatch, roster
    ):
        """RUN 4, 18:58:49 EXACTLY. chunk 3 validated green with 4 passing tests;
        the optional post-pass audit then hit its 240s cap, local_llm exited 1, and
        the LocalLLMError unwound the loop. The run was recorded `failed`, the chunk
        was left `active`, and chunk 4 never started -- real work destroyed by a
        stage that only produces commentary."""
        audit = Roster({**roster._data, "review_on_pass": True})
        h = _Harness(tmp_path, monkeypatch, audit)
        monkeypatch.setattr(stages, "run_build", self._passing_build())
        monkeypatch.setattr(stages, "run_validate",
                            lambda *a, **k: _fake("validate", True, "4 test(s) passed"))

        def exploding_review(*a, **k):
            raise LocalLLMError(
                "review: local_llm exited 1: Local model call timed out after 240s"
            )

        monkeypatch.setattr(stages, "run_review", exploding_review)

        rid = h.run()
        assert h.store.chunks(rid)[0].status == "sealed", "the gate had already passed it"
        assert h.store.progress(rid)["sealed"] == 1
        assert h.store.get_run(rid)["status"] == "done"

    def test_the_loop_continues_to_the_next_chunk_after_an_audit_blows_up(
        self, tmp_path, monkeypatch, roster
    ):
        """Run 4 lost chunk 4 entirely -- it was never even started."""
        audit = Roster({**roster._data, "review_on_pass": True})
        h = _Harness(tmp_path, monkeypatch, audit)
        monkeypatch.setattr(stages, "run_build", self._passing_build())
        monkeypatch.setattr(stages, "run_validate",
                            lambda *a, **k: _fake("validate", True, "1 test passed"))
        monkeypatch.setattr(stages, "run_review",
                            lambda *a, **k: (_ for _ in ()).throw(LocalLLMError("boom")))

        rid = h.run(chunks=3)
        assert h.store.progress(rid)["sealed"] == 3, "every chunk must still be built"

    def test_a_model_failure_is_a_failed_stage_not_a_dead_run(
        self, tmp_path, monkeypatch, roster
    ):
        """`llm.call` raises on ANY non-zero exit, and a timeout is one. Before this,
        a single slow call ended the run from inside a worker thread."""
        h = _Harness(tmp_path, monkeypatch, roster)
        calls = {"n": 0}

        def flaky_build(spec, goal, chunk, project, *a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise LocalLLMError("local_llm exited 1: timed out after 240s")
            project.write(chunk.module, "def f():\n    return 1\n")
            return _fake("build", True, "wrote", files=[chunk.module])

        monkeypatch.setattr(stages, "run_build", flaky_build)
        monkeypatch.setattr(stages, "run_validate",
                            lambda *a, **k: _fake("validate", True, "1 test passed"))

        rid = h.run()
        assert h.store.chunks(rid)[0].status == "sealed"
        assert h.kinds("stage_error"), "the failure must be reported, not swallowed"
        assert "timed out" in h.kinds("stage_error")[0]["detail"]

    def test_the_seal_is_recorded_before_the_audit_runs(
        self, tmp_path, monkeypatch, roster
    ):
        """Ordering is the mechanism, so assert the ordering itself rather than only
        its happy-path consequence."""
        audit = Roster({**roster._data, "review_on_pass": True})
        h = _Harness(tmp_path, monkeypatch, audit)
        seen: list[str] = []

        monkeypatch.setattr(stages, "run_build", self._passing_build())
        monkeypatch.setattr(stages, "run_validate",
                            lambda *a, **k: _fake("validate", True, "1 test passed"))

        def observing_review(spec, chunk, *a, **k):
            seen.append(h.store.chunks(h.eng.status.run_id)[0].status)
            return _fake("review", True, "a finding")

        monkeypatch.setattr(stages, "run_review", observing_review)
        h.run()
        assert seen == ["sealed"], "the chunk must already be sealed when the audit starts"

    def test_audit_findings_still_reach_the_sealed_event(
        self, tmp_path, monkeypatch, roster
    ):
        """Sealing early must not cost the audit's output when it does succeed."""
        audit = Roster({**roster._data, "review_on_pass": True})
        h = _Harness(tmp_path, monkeypatch, audit)
        monkeypatch.setattr(stages, "run_build", self._passing_build())
        monkeypatch.setattr(stages, "run_validate",
                            lambda *a, **k: _fake("validate", True, "1 test passed"))
        monkeypatch.setattr(stages, "run_review",
                            lambda *a, **k: _fake("review", True, "off-by-one in the edge case"))

        h.run()
        (sealed,) = h.kinds("chunk_sealed")
        assert "off-by-one" in sealed["review"]


class TestAuditIsOptIn:
    def test_review_on_pass_defaults_to_false(self, roster):
        """It produced nothing that changed any code in run 4, then ended the run."""
        assert roster.review_on_pass is False
        assert Roster({"stages": roster._data["stages"]}).review_on_pass is False

    def test_a_failed_validation_still_gets_its_diagnosis(self, tmp_path, monkeypatch, roster):
        """The load-bearing half: review after a FAILURE is what makes a retry
        smarter than a re-roll, and must survive the default flip."""
        h = _Harness(tmp_path, monkeypatch, roster)
        reviews = {"n": 0}

        def fake_build(spec, goal, chunk, project, *a, **k):
            project.write(chunk.module, f"def f():\n    return {reviews['n']}\n")
            return _fake("build", True, "wrote", files=[chunk.module])

        def counting(*a, **k):
            reviews["n"] += 1
            return _fake("review", True, "root cause")

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_validate",
                            lambda *a, **k: _fake("validate", False, "E   assert 5 == 6"))
        monkeypatch.setattr(stages, "run_review", counting)

        h.run()
        assert reviews["n"] == roster.max_build_attempts


# ---------------------------------------------------------------------------
# stale process detection
# ---------------------------------------------------------------------------

class TestStaleSourceDetection:
    def test_a_clean_checkout_is_not_stale(self):
        loaded, on_disk, stale = stale_sources()
        assert loaded == on_disk and not stale

    def test_an_edit_after_import_is_detected(self, monkeypatch):
        """Exactly run 4: the files changed at 18:30, the goal ran at 18:39, and the
        process had bound its imports before either."""
        monkeypatch.setattr(config_mod, "SOURCE_FINGERPRINT", "0000deadbeef")
        loaded, on_disk, stale = stale_sources()
        assert stale and loaded == "0000deadbeef" and on_disk != loaded

    def test_the_run_is_warned_before_any_model_time_is_spent(
        self, tmp_path, monkeypatch, roster
    ):
        monkeypatch.setattr(config_mod, "SOURCE_FINGERPRINT", "0000deadbeef")
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
        events: list[dict] = []
        store = Store(tmp_path / "state.db")
        eng = engine_mod.Engine(roster=roster, store=store,
                                modelctl=ModelControl(roster, lms_bin=""),
                                listener=events.append)
        monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _zero())
        monkeypatch.setattr(
            stages, "run_plan",
            lambda *a, **k: stages.StageResult(
                "plan", True, "1 chunk", 0.1, "m",
                payload=[{"name": "c", "module": "c.py", "spec": "s", "acceptance": "a"}],
            ),
        )
        asyncio.run(eng.start("a goal"))
        warned = [e for e in events if e.get("kind") == "stale_source"]
        assert warned, "a stale process must say so"
        assert "OLD CODE" in warned[0]["detail"]

    def test_the_run_records_its_contract_and_source(self, tmp_path, monkeypatch, roster):
        """So the next diagnosis is a lookup, not a forensic prompt diff."""
        store = Store(tmp_path / "state.db")
        rid = store.create_run("g", "p", "best_per_stage",
                               contract="defi_live", source_hash="abc123")
        row = store.get_run(rid)
        assert row["contract"] == "defi_live"
        assert row["source_hash"] == "abc123"

    def test_an_older_database_is_migrated_not_rejected(self, tmp_path):
        """state.db predates these columns and holds runs 1-4; losing it would lose
        the evidence every fix in projectstatus.md was derived from."""
        import sqlite3
        p = tmp_path / "old.db"
        con = sqlite3.connect(p)
        con.executescript(
            "CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, goal TEXT NOT NULL,"
            " project TEXT NOT NULL, policy TEXT NOT NULL,"
            " status TEXT NOT NULL DEFAULT 'planning', created_at REAL NOT NULL,"
            " finished_at REAL);"
            "INSERT INTO runs (goal,project,policy,created_at) VALUES ('old','p','x',1.0);"
        )
        con.commit()
        con.close()

        store = Store(p)  # must migrate in place
        cols = {r["name"] for r in store.db.execute("PRAGMA table_info(runs)")}
        assert {"contract", "source_hash"} <= cols
        assert store.get_run(1)["goal"] == "old", "existing rows must survive"


# ---------------------------------------------------------------------------
# the facts run 4 proved were missing
# ---------------------------------------------------------------------------

class TestContractIsVisibleAndSwitchable:
    """Run 5's wall was one word wide.

    The planner refused a BSC goal under `strict` in 4.1s -- correct behaviour --
    while `defi_live`, written for exactly that goal, sat unselected in the same
    file. The TUI showed `policy` but never the contract, the refusal never named
    the profile that would allow it, and the only ways to switch were editing JSON
    or relaunching. Nothing was broken; the loop was just unusable for the thing it
    had been built to do.
    """

    def test_the_refusal_names_the_profile_that_would_allow_it(
        self, tmp_path, monkeypatch, roster
    ):
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
        strict = Roster({**roster._data, "contract_profile": "strict"})
        events: list[dict] = []
        eng = engine_mod.Engine(
            roster=strict, store=Store(tmp_path / "state.db"),
            modelctl=ModelControl(strict, lms_bin=""), listener=events.append,
        )
        monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _zero())
        monkeypatch.setattr(
            stages, "run_plan",
            lambda *a, **k: stages.StageResult(
                "plan", False, "INFEASIBLE: requires blockchain interaction",
                4.1, "m", payload="infeasible",
            ),
        )
        with pytest.raises(stages.InfeasibleGoal):
            asyncio.run(eng.start("build a swap function for pancakeswap on bnb chain"))

        (ev,) = [e for e in events if e.get("kind") == "infeasible"]
        assert ev["contract"] == "strict"
        assert "defi_live" in ev["alternatives"], "the remedy must be named"

    def test_the_engine_exposes_the_profiles_it_could_switch_to(self, roster):
        assert "strict" in roster.contract_profiles
        assert "defi_live" in roster.contract_profiles


class TestFactsGapsFromRun4:
    @pytest.fixture
    def facts(self) -> str:
        data = json.loads(ROSTER_PATH.read_text(encoding="utf-8"))
        return "\n".join(data["contracts"]["defi_live"]["reference_facts"])

    def test_the_rpc_url_is_supplied(self, facts):
        """Run 4 chunk 1 invented `https://api.binance.org/api/v3/bnb/...` and two
        other URLs across three attempts. Addresses were in the facts; the endpoint
        was not, so the model had nothing to be right with."""
        assert "https://bsc-dataseed.binance.org" in facts
        assert "NO REST API" in facts

    def test_pair_resolution_is_steered_away_from_arithmetic(self, facts):
        """Run 3 concatenated two token addresses to 'derive' a pair address."""
        assert "getPair(address,address) = 0xe6a43905" in facts
        assert "NEVER derive it by concatenating" in facts

    def test_the_fee_formula_is_given_rather_than_recalled(self, facts):
        assert "9975" in facts and "10000" in facts

    def test_every_selector_in_the_facts_is_really_keccak(self, facts):
        """These are handed to the builder as truth and trusted by the gate, so a
        typo here would be laundered into generated code as a verified fact."""
        import re

        from eth_utils import keccak

        found = re.findall(r"selector (.+?) = (0x[0-9a-f]{8})", facts)
        assert len(found) >= 10, f"expected the full selector table, got {len(found)}"
        for sig, claimed in found:
            assert "0x" + keccak(text=sig)[:4].hex() == claimed, sig

    def test_the_facts_still_carry_their_unverified_marker(self, facts):
        assert "UNVERIFIED" in facts

    def test_the_worst_case_build_prompt_still_fits_the_context_window(self):
        """Facts are the one part of the prompt that grows every time a run finds
        something the model did not know, and they grow by hand. Local context is
        8192 tokens and an overflow comes back as an HTTP 400, not a shorter answer,
        so the ceiling has to be a test rather than a habit.

        Budget: worst-case prompt + the build stage's own max_tokens must fit.
        """
        roster = Roster(dict(
            json.loads(ROSTER_PATH.read_text(encoding="utf-8")),
            contract_profile="defi_live",
        ))
        c = roster.contract
        prompt = stages.BUILD_PROMPT.format(
            goal="g" * 60, name="n", spec="s" * 200, acceptance="a" * 200,
            module="m.py", test_path="tests/test_m.py",
            research="r" * 2500, existing="e" * 6000,
            facts=c.facts_text(), rules=c.rules_text(),
            feedback=stages.RETRY_FEEDBACK.format(
                failure="f" * 3000, review="v" * 2000,
                history=stages.HISTORY_BLOCK.format(items="i" * 900),
            ),
        )
        approx_tokens = len(prompt) // 4          # deliberately crude and pessimistic
        max_tokens = roster.stage("build").max_tokens or 3000
        assert approx_tokens + max_tokens <= 8192, (
            f"worst-case build prompt ~{approx_tokens} tok + {max_tokens} max_tokens "
            f"exceeds the 8192 local context. Trim reference_facts or the snapshots."
        )
