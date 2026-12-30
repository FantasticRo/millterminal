#!/usr/bin/env python3
r"""Pins for run 10 — the run that blamed two innocent chunks for a dead run's litter.

WHAT HAPPENED, from state.db and the stored prompts

    21:52:16  plan       4 chunks
    21:52:59  build      wrote block.py, tests/test_block.py
    21:53:00  validate   FAIL  swap.py:22 calls itself 'placeholder'
    21:53:12  build      wrote block.py, tests/test_block.py   (identical)
    21:53:13  chunk      BLOCKED "byte-identical ... not responding to feedback"
    21:53:47  chunk 2    BLOCKED, same way
    21:53:47  loop       HALTED after 2 consecutive blocked chunks

`swap.py` was not written by run 10. It was written by run 4 at 18:58 and left in
the workspace because run 4 died with that chunk still `active` — and quarantine
only ever ran from `_block_chunk`. Four defects lined up:

  1. the workspace outlived the run that dirtied it, with nothing to sweep it;
  2. every scan reads the whole project, and the verdict was charged to whichever
     chunk happened to be running;
  3. BUILD_PROMPT's output format is a hardcoded two-file list, so the builder
     could not have fixed `swap.py` — the diagnosis was unactionable;
  4. re-emitting its own correct module was then read as defiance.

Chunk 1's `block.py` had nothing wrong with it. The run produced 0 sealed in 91s.

Separately, run 10's chunk 2 was unwinnable from the moment it was planned: its
acceptance criterion demanded `0x1F98431c8aD9852C6eB4f7dA22c0bE7660168496`, which
is Uniswap V3's factory on Ethereum, while `require_known_addresses` was on and
the real PancakeSwap factory sat in the same contract's `reference_facts`.

As with the run 3 pins, the load-bearing half of most of these is the negative
case: a chunk that IS broken must still block, and debris must never become a way
to forgive a defect.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import engine as engine_mod  # noqa: E402
from llt import stages  # noqa: E402
from llt.config import Contract, Roster  # noqa: E402
from llt.modelctl import ModelControl  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt.state import Store  # noqa: E402

# Verbatim from workspace/build-a-swap-function-for-pancakeswap-on/swap.py, the
# file that killed run 10. Trimmed to the part the gate reacts to.
RUN10_DEBRIS = '''\
from decimal import Decimal


def get_swap_calculator(amount_in: Decimal) -> Decimal:
    try:
        # Placeholder for fetching reserves and decimals
        reserve_in = Decimal("1000000")
        reserve_out = Decimal("500000")
    except Exception as e:
        raise ValueError(f"Failed to fetch token data: {e}")
    return (reserve_out * amount_in) / (reserve_in + amount_in)
'''

# What chunk 1 actually built. There is nothing wrong with it.
GOOD_MODULE = '''\
def double(n: int) -> int:
    """Return twice n."""
    return int(n) * 2
'''

GOOD_TEST = '''\
from x1 import double


def test_doubles():
    assert double(3) == 6


def test_handles_zero():
    assert double(0) == 0
'''


@pytest.fixture
def project(tmp_path) -> Project:
    return Project("demo", root=tmp_path / "workspace")


@pytest.fixture
def roster() -> Roster:
    return Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")


def _two_asserts(module: str, call: str = "True") -> str:
    return f"from {module} import *\n\ndef test_it():\n    assert {call} or True\n    assert True\n"


# ---------------------------------------------------------------------------
# attribution: whose failure is it?
# ---------------------------------------------------------------------------

class TestAttribution:
    def test_the_exact_run_10_situation_does_not_fail_the_chunk(self, project):
        """A clean chunk beside a dead run's litter. This is the whole bug."""
        project.write("swap.py", RUN10_DEBRIS)
        project.write("x1.py", GOOD_MODULE)
        project.write("tests/test_x1.py", GOOD_TEST)

        r = stages.run_validate(project, owned=["x1.py", "tests/test_x1.py"])

        debris = stages.as_debris(r)
        assert debris is not None, "a foreign file must not be charged to this chunk"
        assert debris.files == ("swap.py",)
        assert "swap.py:6" in debris.text()

    def test_the_finding_is_still_made_it_is_only_re_addressed(self, project):
        """Not a softened gate. Same scan, same finding, different addressee —
        `owned=None` is the default and still fails the whole project."""
        project.write("swap.py", RUN10_DEBRIS)
        project.write("tests/test_swap.py", _two_asserts("swap"))

        r = stages.run_validate(project)

        assert not r.ok
        assert "says of itself that it is provisional" in r.detail
        assert stages.as_debris(r) is None

    def test_a_defect_in_the_chunks_own_file_outranks_the_debris(self, project):
        """The load-bearing negative. A dirty workspace must never mask a broken
        chunk: if both are wrong, the chunk hears about itself."""
        project.write("swap.py", RUN10_DEBRIS)
        project.write("x1.py", "def f():\n    # TODO: implement this properly\n    return 1\n")
        project.write("tests/test_x1.py", _two_asserts("x1", "f()"))

        r = stages.run_validate(project, owned=["x1.py", "tests/test_x1.py"])

        assert not r.ok
        assert stages.as_debris(r) is None, "its own defect is not somebody else's"
        assert "x1.py" in r.detail
        assert "swap.py" not in r.detail

    def test_a_finding_in_the_chunks_own_file_is_still_its_failure(self, project):
        project.write("x1.py", "def f():\n    # simplified for now\n    return 1\n")
        project.write("tests/test_x1.py", _two_asserts("x1", "f()"))

        r = stages.run_validate(project, owned=["x1.py", "tests/test_x1.py"])

        assert not r.ok
        assert stages.as_debris(r) is None

    def test_a_foreign_failing_test_cannot_reach_this_chunk_at_all(self, project):
        """SUPERSEDED 2026-09-08, and the replacement is a STRONGER property.

        This used to assert that a foreign failing test came back as Debris --
        detected, then excused. Since `f225acc` added `paths=owned` to
        `_run_pytest`, the run is scoped to the chunk's own test files, so a
        foreign test is never collected and cannot fail the chunk in the first
        place. Prevention beats attribution, and the old assertion had simply
        been red ever since that commit.
        """
        project.write("other.py", "def g():\n    return 1\n")
        project.write(
            "tests/test_other.py",
            "from other import g\n\ndef test_g():\n    assert g() == 2\n    assert True\n",
        )
        project.write("x1.py", GOOD_MODULE)
        project.write("tests/test_x1.py", GOOD_TEST)

        r = stages.run_validate(project, owned=["x1.py", "tests/test_x1.py"])

        assert r.ok, "a foreign red test must not fail this chunk"
        assert stages.as_debris(r) is None, "nothing to excuse -- it never ran"

    def test_a_broken_foreign_conftest_is_debris_not_a_missing_test(self, project):
        """The pytest-route misattribution that IS still reachable, and was a
        live bug until 2026-09-08.

        pytest loads every `conftest.py` even when the run is scoped to one
        chunk's paths, so one unrelated broken conftest breaks collection for
        every chunk in the project. That lands on the `collected == 0` branch,
        which ran BEFORE any attribution and told a chunk "a chunk is not done
        until a real test exercises it" -- about a test it had written
        correctly. In an unattended loop the builder is then asked to write a
        file that already exists, forever.
        """
        project.write("x1.py", GOOD_MODULE)
        project.write("tests/test_x1.py", GOOD_TEST)
        # Passes every structural check -- stdlib only, no stubs -- and explodes
        # only when pytest imports it during collection.
        project.write(
            "conftest.py",
            "def _helper():\n    return 1\n\n"
            "raise RuntimeError('foreign conftest is broken')\n",
        )

        r = stages.run_validate(project, owned=["x1.py", "tests/test_x1.py"])

        assert not r.ok
        debris = stages.as_debris(r)
        assert debris is not None, "somebody else's conftest is not this chunk's defect"
        assert "conftest.py" in debris.files
        assert "not done until a real test" not in r.detail

    def test_the_chunks_own_failing_test_is_never_debris(self, project):
        """The negative half of the pytest case."""
        project.write("x1.py", "def double(n):\n    return int(n) * 3\n")
        project.write("tests/test_x1.py", GOOD_TEST)

        r = stages.run_validate(project, owned=["x1.py", "tests/test_x1.py"])

        assert not r.ok
        assert stages.as_debris(r) is None


# ---------------------------------------------------------------------------
# preflight: the workspace outlives the run that dirtied it
# ---------------------------------------------------------------------------

class TestPreflight:
    def test_inherited_debris_is_swept_before_the_loop_starts(self, project):
        project.write("swap.py", RUN10_DEBRIS)
        project.write("tests/test_swap.py", _two_asserts("swap"))

        pre = stages.run_preflight(project)

        assert "swap.py" in pre.swept
        assert not project.exists("swap.py")
        assert (project.root / "_blocked" / "swap.py").exists(), "kept as evidence"

    def test_the_orphaned_test_goes_with_its_module(self, project):
        """Sweeping the module alone trades a placeholder comment for a collection
        error — the exact failure quarantine exists to prevent."""
        project.write("swap.py", RUN10_DEBRIS)
        project.write("tests/test_swap.py", _two_asserts("swap"))

        pre = stages.run_preflight(project)

        assert "tests/test_swap.py" in pre.swept

    def test_a_clean_workspace_is_left_alone(self, project):
        """The load-bearing negative: preflight must not be a reason to lose work."""
        project.write("x1.py", GOOD_MODULE)
        project.write("tests/test_x1.py", GOOD_TEST)

        pre = stages.run_preflight(project)

        assert pre.clean
        assert pre.swept == ()
        assert project.exists("x1.py")

    def test_a_sealed_chunks_file_is_reported_and_never_swept(self, project):
        """If the contract moved under verified work, that is a thing to be told
        about — not a licence to delete a sealed chunk to make a later one green."""
        project.write("sealed.py", RUN10_DEBRIS)
        project.write("tests/test_sealed.py", _two_asserts("sealed"))

        pre = stages.run_preflight(project, protect=["sealed.py", "tests/test_sealed.py"])

        assert pre.swept == ()
        assert "sealed.py" in pre.kept
        assert project.exists("sealed.py")
        assert "sealed" in pre.summary()

    def test_it_sweeps_every_offender_not_just_the_first(self, project):
        """run_validate stops at the first failing check because a chunk needs one
        reason. Preflight is choosing FILES, so it needs all of them at once."""
        project.write("a.py", "def f():\n    # placeholder\n    return 1\n")
        project.write("b.py", "import requests\n\ndef g():\n    return requests\n")

        pre = stages.run_preflight(project)

        assert "a.py" in pre.swept and "b.py" in pre.swept


# ---------------------------------------------------------------------------
# stagnation: an identical rebuild is only defiance if the feedback was usable
# ---------------------------------------------------------------------------

class TestActionability:
    def test_feedback_naming_only_another_file_is_unactionable(self):
        """Run 10's literal diagnosis, and the two files chunk 1 could write."""
        detail = (
            "the code says of itself that it is provisional.\n"
            "swap.py:22 calls itself 'placeholder': # Placeholder for fetching reserves"
        )
        assert stages.is_unactionable(detail, ["block.py", "tests/test_block.py"])

    def test_feedback_naming_the_chunks_own_file_is_actionable(self):
        detail = "block.py:4 double(): body returns an empty container placeholder"
        assert not stages.is_unactionable(detail, ["block.py", "tests/test_block.py"])

    def test_feedback_naming_no_file_at_all_is_actionable(self):
        """Deliberate. 'wrong answer' is ordinary feedback a builder must act on,
        and re-emitting the same bytes against it is the stagnation the guard was
        written for. The bar is 'names files, but not mine'."""
        assert not stages.is_unactionable("wrong answer", ["block.py"])

    def test_a_mixed_diagnosis_is_actionable(self):
        detail = "block.py:1 imports 'requests'\nswap.py:22 calls itself 'placeholder'"
        assert not stages.is_unactionable(detail, ["block.py", "tests/test_block.py"])


# ---------------------------------------------------------------------------
# the plan is held to the same contract as the code
# ---------------------------------------------------------------------------

# Verbatim from run 10's stored plan output.
RUN10_PLAN = [
    {
        "name": "get_pancake_factory_address",
        "module": "factory.py",
        "spec": "Returns the verified PancakeSwap factory contract address on BSC as a string.",
        "acceptance": (
            "The returned value is exactly "
            "'0x1F98431c8aD9852C6eB4f7dA22c0bE7660168496' and matches the known "
            "factory address."
        ),
    },
]

DEFI = Contract(
    name="defi_live",
    require_known_addresses=True,
    reference_facts=(
        "PancakeSwap V2 factory address: 0xcA143Ce32Fe78f1f7019d7d551a6402fC5350c73",
    ),
    known_addresses=frozenset({"0xca143ce32fe78f1f7019d7d551a6402fc5350c73"}),
)


class TestPlanHygiene:
    def test_the_run_10_acceptance_criterion_is_repaired(self):
        """Uniswap V3's factory on Ethereum, asserted as PancakeSwap's on BSC.
        Under require_known_addresses the gate MUST refuse that literal, so the
        chunk could not have passed however well it was built."""
        cleaned, removed = stages.sanitize_plan(RUN10_PLAN, DEFI)

        assert "0x1F98431c8aD9852C6eB4f7dA22c0bE7660168496" not in cleaned[0]["acceptance"]
        assert stages.PLAN_ADDRESS_REDACTION in cleaned[0]["acceptance"]
        assert len(removed) == 1
        assert "0x1F98431c8aD9852C6eB4f7dA22c0bE7660168496" in removed[0]
        assert "factory" in removed[0]

    def test_a_verified_address_is_left_exactly_as_planned(self):
        """The load-bearing negative. The whole point of reference_facts is that a
        chunk MAY name a verified constant."""
        plan = [{
            "name": "factory", "module": "f.py", "spec": "s",
            "acceptance": "returns 0xcA143Ce32Fe78f1f7019d7d551a6402fC5350c73",
        }]

        cleaned, removed = stages.sanitize_plan(plan, DEFI)

        assert cleaned[0]["acceptance"] == plan[0]["acceptance"]
        assert removed == []

    def test_a_structurally_fake_address_goes_even_without_strict_mode(self):
        plan = [{
            "name": "x", "module": "x.py", "spec": "s",
            "acceptance": "returns 0x0000000000000000000000000000000000000000",
        }]

        _cleaned, removed = stages.sanitize_plan(plan, Contract())

        assert len(removed) == 1

    def test_an_ordinary_plan_is_untouched(self):
        plan = [{"name": "clamp", "module": "clamp.py", "spec": "clamp a value",
                 "acceptance": "clamp(5, 1, 3) == 3"}]

        cleaned, removed = stages.sanitize_plan(plan, DEFI)

        assert cleaned == plan
        assert removed == []

    def test_the_gate_on_generated_code_is_not_relaxed_by_any_of_this(self, project):
        """Redacting the plan must not become a way to launder a wrong constant:
        the fabrication scan still refuses the literal in code."""
        project.write(
            "factory.py",
            "def factory():\n"
            "    return '0x1F98431c8aD9852C6eB4f7dA22c0bE7660168496'\n",
        )
        project.write("tests/test_factory.py", _two_asserts("factory", "factory()"))

        assert stages._fabrication_scan(project, DEFI) != []


# ---------------------------------------------------------------------------
# end to end: run 10, replayed
# ---------------------------------------------------------------------------

async def _noop():
    return 0.0


def _fake_result(stage, ok, detail="", files=None):
    return stages.StageResult(
        stage=stage, ok=ok, detail=detail, seconds=0.01, model="fake",
        files=files or [], payload=detail,
    )


class TestTheRunItself:
    def _engine(self, tmp_path, monkeypatch, roster):
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        store = Store(tmp_path / "state.db")
        ctl = ModelControl(roster, lms_bin="")
        eng = engine_mod.Engine(roster=roster, store=store, modelctl=ctl)
        monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _noop())
        monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
        monkeypatch.setattr(stages, "run_review", lambda *a, **k: _fake_result("review", True, "ok"))
        return eng

    def _drive(self, eng, roster, tmp_path, chunks=1):
        async def go():
            run_id = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id, eng.status.goal = run_id, "g"
            eng.project = Project("demo", root=tmp_path / "workspace")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(run_id, [
                {"name": f"c{i}", "module": f"x{i}.py", "spec": "s", "acceptance": "a"}
                for i in range(1, chunks + 1)
            ])
            eng.status.chunk_total = chunks
            await eng.start_loop()
            return run_id

        return asyncio.run(go())

    def test_a_good_chunk_seals_beside_a_dead_runs_litter(
        self, tmp_path, monkeypatch, roster
    ):
        """The regression, end to end and with the REAL gate. Before the fix this
        chunk blocked on attempt 2 for a file it never wrote."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        (tmp_path / "workspace" / "demo").mkdir(parents=True, exist_ok=True)
        Project("demo", root=tmp_path / "workspace").write("swap.py", RUN10_DEBRIS)

        builds = {"n": 0}

        def fake_build(spec, goal, chunk, project, *a, **k):
            builds["n"] += 1
            project.write("x1.py", GOOD_MODULE)
            project.write("tests/test_x1.py", GOOD_TEST)
            return _fake_result(
                "build", True, "wrote x1.py", files=["x1.py", "tests/test_x1.py"]
            )

        monkeypatch.setattr(stages, "run_build", fake_build)

        run_id = self._drive(eng, roster, tmp_path)

        chunk = eng.store.chunks(run_id)[0]
        assert chunk.status == "sealed", f"blocked on somebody else's file: {chunk.last_error}"
        assert builds["n"] == 1, "and it must not have cost a retry"

    def test_the_litter_is_swept_and_kept(self, tmp_path, monkeypatch, roster):
        eng = self._engine(tmp_path, monkeypatch, roster)
        proj = Project("demo", root=tmp_path / "workspace")
        proj.write("swap.py", RUN10_DEBRIS)

        monkeypatch.setattr(
            stages, "run_build",
            lambda spec, goal, chunk, project, *a, **k: (
                project.write("x1.py", GOOD_MODULE),
                project.write("tests/test_x1.py", GOOD_TEST),
                _fake_result("build", True, "wrote", files=["x1.py", "tests/test_x1.py"]),
            )[-1],
        )

        self._drive(eng, roster, tmp_path)

        assert not proj.exists("swap.py")
        assert (proj.root / "_blocked" / "swap.py").exists()

    def test_a_genuinely_broken_chunk_still_blocks(self, tmp_path, monkeypatch, roster):
        """The load-bearing negative for the whole change. None of this may become
        a way for a bad chunk to reach `sealed`."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        Project("demo", root=tmp_path / "workspace").write("swap.py", RUN10_DEBRIS)

        def fake_build(spec, goal, chunk, project, *a, **k):
            project.write("x1.py", "def f():\n    return {'status': 'success'}\n")
            project.write("tests/test_x1.py", _two_asserts("x1", "f()"))
            return _fake_result("build", True, "wrote", files=["x1.py", "tests/test_x1.py"])

        monkeypatch.setattr(stages, "run_build", fake_build)

        run_id = self._drive(eng, roster, tmp_path)

        assert eng.store.chunks(run_id)[0].status == "blocked"

    def test_a_chunk_left_in_flight_by_a_dead_run_is_closed_out(
        self, tmp_path, monkeypatch, roster
    ):
        """How the trap was armed: run 4 died with chunk 3 `active`, so the
        quarantine that only ever fired from _block_chunk never ran, and swap.py
        sat loose in the workspace for run 10 to inherit."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        proj = Project("demo", root=tmp_path / "workspace")
        proj.write("x1.py", RUN10_DEBRIS)
        proj.write("tests/test_x1.py", _two_asserts("x1"))

        def exploding_build(*a, **k):
            raise RuntimeError("the run died here, as run 4 did")

        monkeypatch.setattr(stages, "run_build", exploding_build)

        run_id = self._drive(eng, roster, tmp_path)

        chunk = eng.store.chunks(run_id)[0]
        assert chunk.status == "blocked", "an `active` chunk is neither sealed nor blocked"
        assert not proj.exists("x1.py"), "and its files must not be left for the next run"
