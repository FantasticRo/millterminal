#!/usr/bin/env python3
r"""Pins for run 11 — the first run under the repaired loop.

Run 11 is the run that proved the run-10 fixes work and then failed for two new
reasons. Both halves matter:

    2 sealed / 2 blocked of 4; 135s model, 15s swapping

    preflight  swept      quarantined 2 inherited file(s): swap.py, tests/test_swap.py
    plan       redacted   chunk 2 ... 0x1A4f2673598FbC7EaBdDc1e83409611792724913 removed
    chunk 1    SEALED     first attempt
    chunk 2    SEALED     first attempt
    chunk 3    BLOCKED    ImportError: cannot import name 'encode_abi' from 'eth_abi'
    chunk 4    BLOCKED    NameError: name 'get_pancake_swap_contract' is not defined

Chunks 1 and 2 are where run 10 blocked two innocent chunks; preflight and the
plan redaction both fired on real model output. The planner fabricated an address
AGAIN, a different one — so that defect is systematic, not a one-off.

Chunks 3 and 4 failed the same way as each other: code referencing something it
never correctly imported, reported by pytest at COLLECTION time (which aborts the
session), matched by `_SELF_EXPLANATORY` so review was skipped, and therefore
handed to the builder as an error naming only what is ABSENT and never what is
PRESENT. Neither is fixable from that text, so both rebuilt byte-identically and
blocked.

Both are exact work, so both moved into the deterministic gate. The negative cases
below are the load-bearing half: these two scans run over every file on every
attempt, and a false positive blocks correct work — which costs more than the
defect it was added for.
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

ETH = Contract(name="defi_live", allow_imports=frozenset({"eth_abi", "eth_utils"}))


@pytest.fixture
def project(tmp_path) -> Project:
    return Project("demo", root=tmp_path / "workspace")


@pytest.fixture
def roster() -> Roster:
    return Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")


def _two_asserts(module: str, call: str = "True") -> str:
    return f"from {module} import *\n\ndef test_it():\n    assert {call} or True\n    assert True\n"


# ---------------------------------------------------------------------------
# the symbol gate -- run 11 chunk 3
# ---------------------------------------------------------------------------

class TestSymbolGate:
    def test_the_exact_run_11_import_is_refused_and_the_real_name_offered(self, project):
        """`from eth_abi import encode_abi` is the 2.x/3.x spelling; installed is
        5.x, where it is `encode`. The error pytest gave said only what was absent."""
        project.write("calldata.py", "from eth_abi import encode_abi\n\ndef f():\n    return encode_abi\n")

        (problem,) = stages._symbol_scan(project, ETH)

        assert "calldata.py:1" in problem
        assert "encode_abi" in problem
        assert "'encode'" in problem, "naming the real export is the entire point"

    def test_the_correct_import_is_silent(self, project):
        """The load-bearing negative."""
        project.write("calldata.py", "from eth_abi import encode, decode\n\ndef f():\n    return encode\n")

        assert stages._symbol_scan(project, ETH) == []

    def test_a_package_outside_the_contract_is_not_touched(self, project):
        """Scoped to allow_imports: the import gate owns everything else, and
        validate must not go importing the world to find out."""
        project.write("m.py", "from json import nonexistent_thing\n")

        assert stages._symbol_scan(project, Contract()) == []

    def test_a_submodule_import_is_checked_against_the_submodule(self, project):
        """`from eth_abi.abi import x` is scanned in its own namespace: a bad
        name is reported and a real one is not."""
        project.write("m.py", "from eth_abi.abi import encode_abi_nope\n")
        (problem,) = stages._symbol_scan(project, ETH)
        assert "encode_abi_nope" in problem

        project.write("m.py", "from eth_abi.abi import encode\n")
        assert stages._symbol_scan(project, ETH) == []

    def test_an_uninstalled_package_is_the_import_gates_problem_not_this_one(self, project):
        """Two gates must not both claim the same failure, or the message gets
        confusing about which thing to fix."""
        project.write("m.py", "from not_a_real_package_xyz import thing\n")
        contract = Contract(allow_imports=frozenset({"not_a_real_package_xyz"}))

        assert stages._symbol_scan(project, contract) == []

    def test_a_submodule_imported_from_its_package_is_silent(self, project):
        """`from pkg import submodule` is valid even when pkg's __init__ is empty.
        Phase B of the Flint trial refused every `from sample_pkg import fork`."""
        project.write("m.py", "from email import mime\n")
        contract = Contract(allow_imports=frozenset({"email"}))

        assert stages._symbol_scan(project, contract) == []

    def test_a_missing_submodule_is_still_flagged(self, project):
        """The load-bearing negative for the submodule allowance."""
        project.write("m.py", "from email import not_a_submodule_xyz\n")
        contract = Contract(allow_imports=frozenset({"email"}))

        (problem,) = stages._symbol_scan(project, contract)
        assert "not_a_submodule_xyz" in problem

    def test_star_imports_are_not_flagged(self, project):
        project.write("m.py", "from eth_abi import *\n")

        assert stages._symbol_scan(project, ETH) == []

    def test_the_gate_reports_it_before_pytest_ever_runs(self, project):
        """The whole reason this is structural: an unresolvable import fails at
        COLLECTION, which aborts the session for every other chunk too."""
        project.write("calldata.py", "from eth_abi import encode_abi\n\ndef f():\n    return 1\n")
        project.write("tests/test_calldata.py", _two_asserts("calldata", "f()"))

        r = stages.run_validate(project, contract=ETH)

        assert not r.ok
        assert r.detail.startswith("imported names that do not exist")

    def test_the_message_names_its_own_fix_so_review_is_skipped(self):
        """A 14B reasoning model cannot improve on 'it exports encode'."""
        assert stages.is_self_explanatory(
            "imported names that do not exist. The installed package is not the\n"
            "version you remember; use the names it actually exports:\n"
            "calldata.py:1 imports 'encode_abi' from 'eth_abi'"
        )


# ---------------------------------------------------------------------------
# the missing-import gate -- run 11 chunk 4
# ---------------------------------------------------------------------------

class TestMissingImportGate:
    def test_the_exact_run_11_call_is_refused_with_the_import_line(self, project):
        """BUILD_PROMPT shows sibling modules under ALREADY BUILT. Being shown a
        function and being told to import it are not the same instruction."""
        project.write("contract.py", "def get_pancake_swap_contract() -> str:\n    return '0xabc'\n")
        project.write(
            "transaction.py",
            "def build_swap_tx() -> dict:\n"
            "    router = get_pancake_swap_contract()\n"
            "    return {'to': router}\n",
        )

        (problem,) = stages._missing_import_scan(project)

        assert "transaction.py:2" in problem
        assert "defined in contract.py" in problem
        assert "from contract import get_pancake_swap_contract" in problem

    def test_a_properly_imported_sibling_is_silent(self, project):
        """The load-bearing negative: importing between chunks is the design."""
        project.write("contract.py", "def get_addr() -> str:\n    return '0xabc'\n")
        project.write(
            "transaction.py",
            "from contract import get_addr\n\ndef build() -> dict:\n    return {'to': get_addr()}\n",
        )

        assert stages._missing_import_scan(project) == []

    def test_an_aliased_import_is_silent(self, project):
        project.write("contract.py", "def get_addr() -> str:\n    return '0xabc'\n")
        project.write(
            "transaction.py",
            "from contract import get_addr as g\n\ndef build():\n    return g()\n",
        )

        assert stages._missing_import_scan(project) == []

    def test_a_module_import_is_silent(self, project):
        project.write("contract.py", "def get_addr() -> str:\n    return '0xabc'\n")
        project.write(
            "transaction.py",
            "import contract\n\ndef build():\n    return contract.get_addr()\n",
        )

        assert stages._missing_import_scan(project) == []

    def test_calling_a_function_defined_in_the_same_file_is_silent(self, project):
        project.write(
            "m.py",
            "def helper():\n    return 1\n\ndef main():\n    return helper()\n",
        )

        assert stages._missing_import_scan(project) == []

    def test_recursion_is_silent(self, project):
        project.write("m.py", "def fact(n):\n    return 1 if n <= 1 else n * fact(n - 1)\n")

        assert stages._missing_import_scan(project) == []

    def test_builtins_are_silent(self, project):
        project.write("m.py", "def f(xs):\n    return sorted(len(str(x)) for x in xs)\n")

        assert stages._missing_import_scan(project) == []

    def test_a_local_variable_holding_a_callable_is_silent(self, project):
        project.write("other.py", "def cb():\n    return 1\n")
        project.write(
            "m.py",
            "def run(fn):\n    cb = fn\n    return cb()\n",
        )

        assert stages._missing_import_scan(project) == []

    def test_a_parameter_shadowing_a_sibling_name_is_silent(self, project):
        """A parameter named like another module's function is ordinary Python."""
        project.write("other.py", "def cb():\n    return 1\n")
        project.write("m.py", "def run(cb):\n    return cb()\n")

        assert stages._missing_import_scan(project) == []

    def test_a_name_defined_nowhere_is_left_to_pytest(self, project):
        """Deliberately narrow. This fires only when we can PROVE the name exists
        in another project file, which is what makes the message exact. A NameError
        for something that exists nowhere already has a clear traceback."""
        project.write("m.py", "def f():\n    return totally_undefined_thing()\n")

        assert stages._missing_import_scan(project) == []

    def test_an_import_inside_a_function_still_counts_as_imported(self, project):
        """A deferred import binds the name just as a top-level one does. Missing
        this would flag correct code on every attempt."""
        project.write("contract.py", "def get_addr() -> str:\n    return '0xabc'\n")
        project.write(
            "transaction.py",
            "def build():\n    from contract import get_addr\n    return get_addr()\n",
        )

        assert stages._missing_import_scan(project) == []

    def test_an_except_alias_is_silent(self, project):
        """`except E as e` binds a bare string on the handler, not a Name node."""
        project.write("other.py", "def err():\n    return 1\n")
        project.write(
            "m.py",
            "def f():\n"
            "    try:\n"
            "        return 1\n"
            "    except ValueError as err:\n"
            "        return err()\n",
        )

        assert stages._missing_import_scan(project) == []

    def test_a_lambda_parameter_is_silent(self, project):
        project.write("other.py", "def cb():\n    return 1\n")
        project.write("m.py", "run = lambda cb: cb()\n")

        assert stages._missing_import_scan(project) == []

    def test_a_test_file_calling_its_module_correctly_is_silent(self, project):
        project.write("m.py", "def f():\n    return 1\n")
        project.write("tests/test_m.py", "from m import f\n\ndef test_f():\n    assert f() == 1\n    assert True\n")

        assert stages._missing_import_scan(project) == []


# ---------------------------------------------------------------------------
# the redaction reads as an instruction, not as a value
# ---------------------------------------------------------------------------

class TestRedactionWording:
    def test_the_marker_cannot_be_mistaken_for_a_return_value(self):
        """Run 11 chunk 2 returned the RIGHT address but wrote the old marker into
        its docstring as the claimed return value. It read like a string literal."""
        marker = stages.PLAN_ADDRESS_REDACTION

        assert marker.startswith("[")
        assert "VERIFIED CONSTANTS" in marker
        assert "do not" in marker.lower()

    def test_a_fabricated_plan_address_is_still_removed(self):
        plan = [{"name": "f", "module": "f.py", "spec": "s",
                 "acceptance": "returns exactly '0x1A4f2673598FbC7EaBdDc1e83409611792724913'"}]
        contract = Contract(require_known_addresses=True)

        cleaned, removed = stages.sanitize_plan(plan, contract)

        assert "0x1A4f2673598FbC7EaBdDc1e83409611792724913" not in cleaned[0]["acceptance"]
        assert len(removed) == 1


# ---------------------------------------------------------------------------
# the facts block is an input to the gate, not just to the prompt
# ---------------------------------------------------------------------------

class TestFactsAreNotAWhitelistLoophole:
    def test_an_example_address_in_the_facts_would_whitelist_itself(self):
        """A trap worth pinning, walked into while fixing run 12. `known_addresses`
        is DERIVED from `reference_facts`, so writing 'never invent an address like
        0x1234...' into the facts silently marks 0x1234... human-verified and the
        fabrication gate stops refusing it. Prose about addresses must not contain
        address literals."""
        contract = Contract.from_dict({
            "reference_facts": [
                "Router: 0x10ED43C6E978F3EBC75B53D8A95068378D12E765",
                "Never invent a placeholder like 0x1234567890123456789012345678901234567890",
            ],
            "require_known_addresses": True,
        })

        assert "0x1234567890123456789012345678901234567890" in contract.known_addresses, (
            "this is the trap, stated as fact: the derivation cannot tell prose from "
            "a constant, so the shipped roster must not put a fake address in the facts"
        )

    def test_the_shipped_roster_whitelists_no_fabricated_address(self, roster):
        """The actual guard. Every address the live contract trusts must survive the
        same structural rules the gate applies to generated code."""
        for addr in roster.contract.known_addresses:
            assert stages._fabricated_address(addr) is None, (
                f"{addr} is trusted by the contract but looks invented -- a fact line "
                f"mentioning an example address has whitelisted it"
            )

    def test_the_planner_is_told_not_to_write_addresses_at_all(self):
        """Four runs, four different fabricated addresses in the same slot (run 10
        0x1F9843…, run 11 0x1A4f26…, run 12 0x1A45Ca8F…, run 13 0x1A45Ca89…). At
        100% incidence, redaction is the safety net; not asking for the address is
        the fix. The prompt must say why, not just what -- a rule whose cost is
        invisible is a rule a small model drops under pressure."""
        assert "NEVER write a literal contract address" in stages.PLAN_PROMPT
        assert "IMPOSSIBLE" in stages.PLAN_PROMPT

    def test_the_facts_still_carry_the_library_api(self, roster):
        """Run 11 chunk 3 blocked because nothing said what eth_abi contains."""
        facts = "\n".join(roster.contract.reference_facts)

        assert "encode_abi" in facts, "the wrong name must be named as wrong"
        assert "from eth_abi import encode" in facts


class TestFabricationAdviceFitsTheFile:
    def test_a_test_file_is_told_to_use_a_verified_address(self, project):
        """Run 12. Testing an ABI encoder needs an address as INPUT, so the model
        wrote 0x1234... The gate refused it -- correctly -- and then said 'look it
        up and cite the source, or raise NotImplementedError', which for a fixture
        means nothing to look up and a test that proves nothing."""
        contract = Contract.from_dict({
            "reference_facts": ["WBNB: 0xbb4CdB9CBd767819aD645449CA38C52C33CC2cFe"],
            "require_known_addresses": True,
        })
        project.write(
            "tests/test_calldata.py",
            "ADDR = '0x1234567890123456789012345678901234567890'\n"
            "def test_it():\n    assert ADDR\n    assert True\n",
        )

        (problem,) = stages._fabrication_scan(project, contract)

        assert "a test needs a REAL address" in problem
        assert "0xbb4CdB9CBd767819aD645449CA38C52C33CC2cFe" in problem

    def test_a_module_still_gets_the_production_advice(self, project):
        """The negative half: for a real constant, 'look it up or raise' is right."""
        project.write(
            "router.py",
            "def addr():\n    return '0x1234567890123456789012345678901234567890'\n",
        )

        (problem,) = stages._fabrication_scan(project, Contract())

        assert "a test needs a REAL address" not in problem


# ---------------------------------------------------------------------------
# stagnation buys one diagnosis before it blocks
# ---------------------------------------------------------------------------

class TestEscalationInTheLoop:
    def _engine(self, tmp_path, monkeypatch, roster):
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        eng = engine_mod.Engine(
            roster=roster, store=Store(tmp_path / "state.db"),
            modelctl=ModelControl(roster, lms_bin=""),
        )
        monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _noop())
        monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
        return eng

    def _drive(self, eng, roster, tmp_path):
        async def go():
            run_id = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id, eng.status.goal = run_id, "g"
            eng.project = Project("demo", root=tmp_path / "workspace")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(run_id, [
                {"name": "c1", "module": "x1.py", "spec": "s", "acceptance": "a"}
            ])
            eng.status.chunk_total = 1
            await eng.start_loop()
            return run_id

        return asyncio.run(go())

    def test_an_undiagnosed_stagnant_chunk_gets_the_reviewer_before_blocking(
        self, tmp_path, monkeypatch, roster
    ):
        """Runs 11, 12 and 13 all ended here: self-explanatory failure, review
        skipped, identical rebuild, blocked -- the reasoning model never consulted
        on a chunk that was about to be thrown away. "Not responding to feedback"
        presumes feedback was given."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        reviews = {"n": 0}

        def fake_build(spec, goal, chunk, project, *a, **k):
            project.write("x1.py", "def f():\n    return 1\n")  # identical every time
            return _fake_result("build", True, "wrote", files=["x1.py"])

        def fake_review(*a, **k):
            reviews["n"] += 1
            return _fake_result("review", True, "reorder the parameters")

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_review", fake_review)
        monkeypatch.setattr(
            stages, "run_validate",
            lambda *a, **k: _fake_result(
                "validate", False, "does not compile:\nx1.py: SyntaxError: bad"),
        )

        self._drive(eng, roster, tmp_path)

        assert reviews["n"] == 1, "exactly one diagnosis, spent when the loop stopped moving"

    def test_the_escalation_is_latched_to_once_per_chunk(
        self, tmp_path, monkeypatch, roster
    ):
        """Review is ~95% of model time. A stuck chunk must not become a way to
        spend it repeatedly."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        reviews = {"n": 0}

        monkeypatch.setattr(
            stages, "run_build",
            lambda spec, goal, chunk, project, *a, **k: (
                project.write("x1.py", "def f():\n    return 1\n"),
                _fake_result("build", True, "wrote", files=["x1.py"]),
            )[-1],
        )

        def fake_review(*a, **k):
            reviews["n"] += 1
            return _fake_result("review", True, "advice")

        monkeypatch.setattr(stages, "run_review", fake_review)
        monkeypatch.setattr(
            stages, "run_validate",
            lambda *a, **k: _fake_result(
                "validate", False, "does not compile:\nx1.py: SyntaxError: bad"),
        )

        run_id = self._drive(eng, roster, tmp_path)

        assert reviews["n"] == 1
        assert eng.store.chunks(run_id)[0].status == "blocked", "and it still blocks"

    def test_a_chunk_that_already_had_a_diagnosis_blocks_without_a_second_one(
        self, tmp_path, monkeypatch, roster
    ):
        """The load-bearing negative. When review DID run and the model still
        re-emitted the same bytes, that is the original finding -- not responding to
        feedback -- and more feedback is not the answer."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        reviews = {"n": 0}

        monkeypatch.setattr(
            stages, "run_build",
            lambda spec, goal, chunk, project, *a, **k: (
                project.write("x1.py", "def f():\n    return 1\n"),
                _fake_result("build", True, "wrote", files=["x1.py"]),
            )[-1],
        )

        def fake_review(*a, **k):
            reviews["n"] += 1
            return _fake_result("review", True, "advice")

        monkeypatch.setattr(stages, "run_review", fake_review)
        # NOT self-explanatory, so review runs normally on attempt 1.
        monkeypatch.setattr(
            stages, "run_validate",
            lambda *a, **k: _fake_result("validate", False, "x1.py returned the wrong value"),
        )

        run_id = self._drive(eng, roster, tmp_path)

        assert reviews["n"] == 1, "the normal review, and no escalation on top of it"
        assert eng.store.chunks(run_id)[0].status == "blocked"


# ---------------------------------------------------------------------------
# the loop reports its own crashes -- including from setup work
# ---------------------------------------------------------------------------

async def _noop():
    return 0.0


def _fake_result(stage, ok, detail="", files=None):
    return stages.StageResult(
        stage=stage, ok=ok, detail=detail, seconds=0.01, model="fake",
        files=files or [], payload=detail,
    )


class TestTheLoopNeverVanishes:
    def _engine(self, tmp_path, monkeypatch, roster):
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        store = Store(tmp_path / "state.db")
        eng = engine_mod.Engine(
            roster=roster, store=store, modelctl=ModelControl(roster, lms_bin=""),
        )
        monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _noop())
        monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
        monkeypatch.setattr(stages, "run_review", lambda *a, **k: _fake_result("review", True, "ok"))
        return eng

    def _drive(self, eng, roster, tmp_path):
        async def go():
            run_id = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id, eng.status.goal = run_id, "g"
            eng.project = Project("demo", root=tmp_path / "workspace")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(run_id, [
                {"name": "c1", "module": "x1.py", "spec": "s", "acceptance": "a"}
            ])
            eng.status.chunk_total = 1
            await eng.start_loop()
            return run_id

        return asyncio.run(go())

    def test_a_crash_in_preflight_is_reported_not_swallowed(
        self, tmp_path, monkeypatch, roster
    ):
        """`start_loop` creates a bare task nobody awaits, so anything raised
        outside the loop's own handler becomes an unretrieved-task warning the TUI
        never shows: the run sits at `running` with the log stopped dead. Setup
        work therefore belongs INSIDE the try, and preflight touches the
        filesystem, so it can genuinely fail (a a synced folder sync lock will do it)."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        events: list[dict] = []
        eng.subscribe(events.append)

        def exploding_preflight(*a, **k):
            raise PermissionError("[WinError 32] the file is in use by another process")

        monkeypatch.setattr(stages, "run_preflight", exploding_preflight)
        monkeypatch.setattr(stages, "run_build", lambda *a, **k: _fake_result("build", True))

        run_id = self._drive(eng, roster, tmp_path)

        assert eng.store.get_run(run_id)["status"] == "failed", "never left reading 'running'"
        assert any(e["kind"] == "error" for e in events), "and the failure is visible"

    def test_cleanup_that_also_fails_still_records_the_run_as_failed(
        self, tmp_path, monkeypatch, roster
    ):
        """Trading a reported failure for an invisible one is the exact bargain the
        handler exists to refuse."""
        eng = self._engine(tmp_path, monkeypatch, roster)

        monkeypatch.setattr(
            stages, "run_build",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("build died")),
        )
        monkeypatch.setattr(
            eng, "_reconcile_active",
            lambda *a, **k: (_ for _ in ()).throw(OSError("cleanup died too")),
        )

        run_id = self._drive(eng, roster, tmp_path)

        assert eng.store.get_run(run_id)["status"] == "failed"

    def test_a_locked_file_does_not_take_the_run_down(self, tmp_path, monkeypatch):
        """This tree lives under a synced folder, where a syncing file is transiently
        locked and `replace()` raises PermissionError."""
        proj = Project("demo", root=tmp_path / "workspace")
        proj.write("a.py", "x = 1\n")
        proj.write("b.py", "y = 2\n")

        real_replace = Path.replace

        def flaky(self, target):
            if self.name == "a.py":
                raise PermissionError("[WinError 32] in use by another process")
            return real_replace(self, target)

        monkeypatch.setattr(Path, "replace", flaky)

        moved = proj.quarantine(["a.py", "b.py"])

        assert moved == ["b.py"], "report what actually moved, and keep going"
        assert proj.exists("a.py"), "the locked one stays for the next preflight"
