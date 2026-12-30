#!/usr/bin/env python3
"""Pins for everything run 3 exposed.

Run 3 sealed 0 of 4 chunks in 27.9 minutes, and every defect it found was a rule
the prompts stated and nothing checked. These tests exist so that stays fixed.

The load-bearing half of most of these is the NEGATIVE case -- the gate staying
quiet on legitimate code. A gate with a false positive blocks correct work, which
costs more than the defect it was added for.

Where a test uses run 3's literal output it says so; those are the ones that prove
the fix addresses what actually happened rather than what we imagine happened.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import engine as engine_mod  # noqa: E402
from llt import stages  # noqa: E402
from llt.config import Contract, Roster  # noqa: E402
from llt.modelctl import ModelControl  # noqa: E402
from llt.sandbox import Project  # noqa: E402
from llt.state import Store  # noqa: E402


@pytest.fixture
def project(tmp_path) -> Project:
    return Project("demo", root=tmp_path / "workspace")


@pytest.fixture
def roster() -> Roster:
    return Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")


def _two_asserts(module: str, call: str = "f()") -> str:
    return f"from {module} import *\n\ndef test_it():\n    assert {call} or True\n    assert True\n"


# ---------------------------------------------------------------------------
# the import gate -- the jail repair
# ---------------------------------------------------------------------------

# Verbatim from run 3, workspace/build-a-swap-.../\_blocked/client.py. It blocked
# only because pytest-mock is not installed; nothing checked the import or the POST.
RUN3_CLIENT = '''\
import requests

class BinanceChainClient:
    def __init__(self, rpc_url):
        self.rpc_url = rpc_url

    def get_block_number(self) -> int:
        payload = {"jsonrpc": "2.0", "method": "eth_blockNumber", "params": [], "id": 1}
        response = requests.post(self.rpc_url, json=payload)
        response.raise_for_status()
        return int(response.json().get("result"), 16)
'''


class TestImportGate:
    def test_the_exact_run_3_module_is_refused(self, project):
        """`import requests` + a live POST. One missing dev dependency from sealing."""
        project.write("client.py", RUN3_CLIENT)
        project.write("tests/test_client.py", _two_asserts("client", "True"))
        r = stages.run_validate(project)
        assert not r.ok
        assert "forbidden imports" in r.detail
        assert "requests" in r.detail

    @pytest.mark.parametrize(
        "line",
        ["import json", "import os, sys", "from decimal import Decimal",
         "from collections.abc import Iterable", "import xml.etree.ElementTree as ET"],
    )
    def test_stdlib_is_never_flagged(self, project, line):
        """The load-bearing half: a false positive here blocks correct work."""
        project.write("m.py", f"{line}\n\ndef f():\n    return 1\n")
        assert stages._import_scan(project, Contract()) == []

    def test_project_local_imports_are_allowed(self, project):
        """Later chunks import earlier ones by design; that must not read as third-party."""
        project.write("fees.py", "def fee():\n    return 1\n")
        project.write("swap.py", "from fees import fee\n\ndef f():\n    return fee()\n")
        assert stages._import_scan(project, Contract()) == []

    def test_relative_imports_are_not_flagged(self, project):
        project.write("m.py", "from . import sibling\n")
        assert stages._import_scan(project, Contract()) == []

    def test_pytest_is_allowed_because_the_tests_need_it(self, project):
        project.write("tests/test_x.py", "import pytest\n\ndef test_a():\n    assert True\n    assert 1\n")
        assert stages._import_scan(project, Contract()) == []

    def test_project_mode_permits_an_approved_package(self, project):
        """The DeFi contract. Same gate, different data -- not a code change."""
        project.write("m.py", "import web3\n\ndef f():\n    return web3\n")
        assert stages._import_scan(project, Contract()) != []
        permissive = Contract(allow_imports=frozenset({"web3"}))
        assert stages._import_scan(project, permissive) == []

    def test_the_refusal_names_the_module_and_the_line(self, project):
        project.write("m.py", "import os\nimport requests\n")
        (problem,) = stages._import_scan(project, Contract())
        assert "m.py:2" in problem and "requests" in problem


# ---------------------------------------------------------------------------
# the placeholder-comment gate -- what the AST cannot see
# ---------------------------------------------------------------------------

# Verbatim from run 3's sign.py. Fully implemented by shape, so the stub scan is
# correctly silent; the confession is in the comments.
RUN3_SIGN = '''\
def sign_swap_tx(private_key: str, raw_transaction: bytes) -> str:
    """Signs a BNB Chain swap transaction."""
    if not isinstance(private_key, str) or len(private_key.strip()) != 64:
        raise ValueError("Invalid private key")
    # Placeholder for actual signing logic
    signed_hex = "0x" + private_key[:16] * 2  # Simplified example
    return signed_hex
'''


class TestPlaceholderComments:
    def test_run_3_sign_py_is_refused_on_its_own_comments(self, project):
        project.write("sign.py", RUN3_SIGN)
        problems = stages._placeholder_comment_scan(project)
        assert len(problems) == 2
        assert "placeholder" in problems[0].lower()
        assert "simplified" in problems[1].lower()

    def test_the_stub_scan_alone_would_have_missed_it(self, project):
        """The precondition. If this ever starts failing, the comment gate has
        stopped being the thing that catches this shape and the test above is
        passing for the wrong reason."""
        project.write("sign.py", RUN3_SIGN)
        assert stages._stub_scan(project) == [], "shape is not the defect here"

    @pytest.mark.parametrize(
        "src",
        [
            'X = "TODO list app"\n',                      # a string, not a comment
            '"""Docstring mentioning a placeholder."""\n',  # a docstring
            'def f():\n    """Returns a simplified view."""\n    return 1\n',
        ],
    )
    def test_string_literals_are_not_confessions(self, project, src):
        """Tokenised rather than regexed over raw text, exactly so these are quiet."""
        project.write("m.py", src)
        assert stages._placeholder_comment_scan(project) == []

    def test_tests_are_exempt(self, project):
        """'# dummy value' in a fixture is ordinary test-writing."""
        project.write("tests/test_x.py", "# dummy value for the fixture\ndef test_a():\n    assert True\n")
        assert stages._placeholder_comment_scan(project) == []

    def test_ordinary_comments_are_not_flagged(self, project):
        project.write("m.py", "# Convert to base units before comparing.\ndef f():\n    return 1\n")
        assert stages._placeholder_comment_scan(project) == []


# ---------------------------------------------------------------------------
# the secret-leak gate
# ---------------------------------------------------------------------------

class TestSecretLeak:
    def test_run_3_sign_py_leaks_the_private_key(self, project):
        """`"0x" + private_key[:16] * 2` returns half the caller's key as a signature."""
        project.write("sign.py", RUN3_SIGN)
        (problem,) = stages._secret_leak_scan(project)
        assert "private_key" in problem
        assert "signed_hex" in problem, "must name the variable it travelled through"

    @pytest.mark.parametrize(
        "src",
        [
            "def f(private_key):\n    return private_key\n",
            "def f(secret):\n    out = f'sig-{secret}'\n    return out\n",
            "def f(mnemonic):\n    a = mnemonic[:8]\n    b = a + 'x'\n    return b\n",
            "def f(api_key):\n    return {'k': api_key}\n",
        ],
    )
    def test_every_shape_of_exposure_is_caught(self, project, src):
        project.write("m.py", src)
        assert stages._secret_leak_scan(project) != []

    @pytest.mark.parametrize(
        "src",
        [
            # Passing a secret INTO a primitive is the correct thing to do.
            "def f(private_key, tx):\n    return ecdsa_sign(private_key, tx)\n",
            "import hashlib\ndef f(private_key):\n    return hashlib.sha256(private_key).hexdigest()\n",
            # Untainted locals are untouched.
            "def f(private_key, tx):\n    out = tx.hex()\n    return out\n",
            # No secret parameter at all.
            "def f(a, b):\n    return a + b\n",
        ],
    )
    def test_legitimate_use_is_never_flagged(self, project, src):
        """The load-bearing half. Refusing `return sign(key, tx)` would make the
        gate useless for the only domain that needs it."""
        project.write("m.py", src)
        assert stages._secret_leak_scan(project) == []


# ---------------------------------------------------------------------------
# the assertion gate
# ---------------------------------------------------------------------------

class TestAssertionGate:
    def test_a_test_that_asserts_nothing_is_refused(self, project):
        """`collected > 0` only proves a test ran. This is the cheapest fake green."""
        project.write("m.py", "def f():\n    return 1\n")
        project.write("tests/test_m.py", "from m import f\n\ndef test_f():\n    f()\n")
        r = stages.run_validate(project)
        assert not r.ok
        assert "do not assert enough" in r.detail

    def test_one_assertion_is_not_two(self, project):
        project.write("tests/test_m.py", "def test_f():\n    assert True\n")
        assert stages._assertion_scan(project, Contract()) != []

    def test_pytest_raises_counts_as_a_real_check(self, project):
        project.write(
            "tests/test_m.py",
            "import pytest\n\ndef test_f():\n    assert True\n"
            "    with pytest.raises(ValueError):\n        raise ValueError()\n",
        )
        assert stages._assertion_scan(project, Contract()) == []

    def test_the_threshold_comes_from_the_contract(self, project):
        project.write("tests/test_m.py", "def test_f():\n    assert True\n")
        assert stages._assertion_scan(project, Contract(min_assertions=1)) == []
        assert stages._assertion_scan(project, Contract(min_assertions=0)) == []


# ---------------------------------------------------------------------------
# fabricated constants beyond 0x + 40 hex
# ---------------------------------------------------------------------------

class TestNonEvmAddresses:
    def test_the_run_3_bech32_fake_is_flagged(self):
        """From run 3's test_tx.py. Never matched the EVM pattern, so never scanned."""
        reason = stages._fabricated_bech32("bnb1234567890abcdef1234567890abcdef123456")
        assert reason is not None

    @pytest.mark.parametrize(
        "addr",
        [
            "bnb1grpf0955h0ykzq3ar5nmum7y6gdfl6lxfn46h2",
            "cosmos1qypqxpq9qcrsszg2pvxq6rs0zqg3yyc5lzv7xu",
        ],
    )
    def test_genuine_bech32_is_never_flagged(self, addr):
        assert stages._fabricated_bech32(addr) is None

    def test_a_bech32_fake_in_a_test_file_fails_validation(self, project):
        project.write("m.py", "def f():\n    return 1\n")
        project.write(
            "tests/test_m.py",
            "WALLET = 'bnb1234567890abcdef1234567890abcdef123456'\n\n"
            "def test_f():\n    assert WALLET\n    assert len(WALLET) > 10\n",
        )
        r = stages.run_validate(project)
        assert not r.ok
        assert "invented" in r.detail


class TestKnownAddresses:
    REAL_USDT = "0x55d398326f99059fF775485246999027B3197955"

    def test_a_known_address_is_never_a_finding(self, project):
        project.write("m.py", f"USDT = '{self.REAL_USDT}'\n")
        c = Contract(known_addresses=frozenset({self.REAL_USDT.lower()}))
        assert stages._fabrication_scan(project, c) == []

    def test_strict_mode_demands_every_address_be_verified(self, project):
        """The answer to run 3's one-character typo of a real address, which has
        full entropy and no period and so is invisible to the structural rules."""
        typo = "0x25d398326f99059fF775485246999027B3197955"
        project.write("m.py", f"USDT = '{typo}'\n")
        assert stages._fabricated_address(typo) is None, "precondition: structure cannot see it"
        strict = Contract(
            require_known_addresses=True,
            known_addresses=frozenset({self.REAL_USDT.lower()}),
        )
        assert stages._fabrication_scan(project, strict) != []

    def test_strict_mode_is_off_by_default(self):
        assert Contract().require_known_addresses is False


# ---------------------------------------------------------------------------
# the network jail
# ---------------------------------------------------------------------------

class TestNetworkIsolation:
    def test_generated_tests_cannot_open_a_socket(self, project):
        """The hole run 3 walked up to. `_clean_env` scrubs variables and stops
        nothing; validate EXECUTES model-written code, so this is the difference
        between a sandbox and a directory."""
        project.write("m.py", "def f():\n    return 1\n")
        project.write(
            "tests/test_m.py",
            "import socket\n\ndef test_net():\n"
            "    s = socket.socket()\n"
            "    s.connect(('example.com', 80))\n"
            "    assert True\n    assert True\n",
        )
        r = stages.run_validate(project)
        assert not r.ok
        assert "network access is disabled" in r.detail

    def test_the_block_is_lifted_when_the_contract_allows_it(self, tmp_path):
        """Project mode again: same machinery, different data. Asserted by probing
        for the patch rather than by opening a socket, so the test needs no network
        of its own."""
        p = Project("net", root=tmp_path / "ws")
        p.write("m.py", "def f():\n    return 1\n")
        p.write(
            "tests/test_m.py",
            "import socket\n\ndef test_net():\n"
            "    assert hasattr(socket.socket, 'connect')\n"
            "    assert socket.socket.connect.__name__ != '_deny'\n",
        )
        rc, out, collected = stages._run_pytest(p, Contract(allow_network=True))
        assert rc == 0, out

    def test_offline_tests_are_unaffected(self, project):
        """The load-bearing half: blocking sockets must not break ordinary tests."""
        project.write("m.py", "def add(a, b):\n    return a + b\n")
        project.write(
            "tests/test_m.py",
            "from m import add\n\ndef test_add():\n    assert add(1, 2) == 3\n    assert add(0, 0) == 0\n",
        )
        r = stages.run_validate(project)
        assert r.ok, r.detail


# ---------------------------------------------------------------------------
# every HARD RULE is now backed by a gate
# ---------------------------------------------------------------------------

class TestContractAndPrompts:
    def test_the_build_prompt_states_the_contract_it_is_held_to(self):
        c = Contract()
        prompt = stages.BUILD_PROMPT.format(
            goal="g", name="n", spec="s", acceptance="a", module="m.py",
            test_path="tests/test_m.py", research="r", existing="e", feedback="",
            rules=c.rules_text(), facts=c.facts_text(),
        )
        assert "Standard library ONLY" in prompt
        assert "NO network access" in prompt

    def test_the_reviewer_is_told_the_rules_it_prescribes_against(self):
        """6 of run 3's 12 reviews prescribed 'pip install pytest-mock' or
        'implement proper ECDSA signing' -- correct diagnoses, both forbidden."""
        prompt = stages.REVIEW_FAIL_PROMPT.format(
            name="n", spec="s", acceptance="a", source="src", result="boom",
            rules=Contract().rules_text(),
        )
        assert "Standard library ONLY" in prompt
        assert "INFEASIBLE:" in prompt
        assert "Do not propose installing" in prompt

    def test_the_rules_track_the_contract_rather_than_being_restated(self):
        assert "web3" in Contract(allow_imports=frozenset({"web3"})).rules_text()
        assert "Network access is permitted" in Contract(allow_network=True).rules_text()

    def test_the_strict_profile_is_still_genuinely_strict(self, roster):
        """The shipped DEFAULT is `defi_live` since run 5 -- see
        test_the_shipped_default_is_defi_live_by_choice. What must not drift is the
        `strict` profile itself, which is the safe-to-leave-overnight option."""
        c = Roster({**roster._data, "contract_profile": "strict"}).contract
        assert c.allow_imports == frozenset()
        assert c.allow_network is False
        assert c.min_assertions == 2


class TestPlanFeasibility:
    def test_an_infeasible_verdict_is_not_a_chunk_list(self, monkeypatch):
        """Run 3 decomposed a goal needing web3, a live RPC and secp256k1 into four
        chunks and spent 27.9 minutes discovering that one chunk at a time."""
        monkeypatch.setattr(
            stages, "call",
            lambda *a, **k: stages.LLMResult(
                text='{"infeasible": "needs secp256k1 signing and a live RPC"}',
                seconds=1.0, model="fake", role="extract",
            ),
        )
        spec = stages.StageSpec(name="plan", model="fake", role="extract")
        r = stages.run_plan(spec, "build a swap function for pancakeswap")
        assert not r.ok
        assert r.payload == "infeasible"
        assert "secp256k1" in r.detail

    def test_a_normal_plan_still_parses(self, monkeypatch):
        monkeypatch.setattr(
            stages, "call",
            lambda *a, **k: stages.LLMResult(
                text='[{"name": "a", "module": "a.py", "spec": "s", "acceptance": "x"}]',
                seconds=1.0, model="fake", role="extract",
            ),
        )
        spec = stages.StageSpec(name="plan", model="fake", role="extract")
        r = stages.run_plan(spec, "something buildable")
        assert r.ok and len(r.payload) == 1


class TestSelfExplanatoryFailures:
    @pytest.mark.parametrize(
        "detail",
        [
            "E   fixture 'mocker' not found",
            "NameError: name 'Decimal' is not defined",
            "ModuleNotFoundError: No module named 'web3'",
            "forbidden imports. There is no install step",
            "the code says of itself that it is provisional",
            "a secret is being returned to the caller",
        ],
    )
    def test_a_failure_that_names_its_own_cause_needs_no_reasoning_model(self, detail):
        assert stages.is_self_explanatory(detail)

    @pytest.mark.parametrize(
        "detail",
        [
            "E   assert 5 == 6",
            "pytest exited 1:\nE   AssertionError: expected 100 base units, got 10",
            "boom",
        ],
    )
    def test_a_wrong_answer_still_earns_a_diagnosis(self, detail):
        """The load-bearing half: review exists for exactly these, and skipping one
        would turn every retry back into the blind re-roll this project rejects."""
        assert not stages.is_self_explanatory(detail)


# ---------------------------------------------------------------------------
# the loop's own guards
# ---------------------------------------------------------------------------

def _fake_result(stage, ok, detail="", files=None):
    # payload mirrors the real stages: research and review carry their text there,
    # and the engine reads payload rather than detail.
    return stages.StageResult(
        stage=stage, ok=ok, detail=detail, seconds=0.01, model="fake",
        files=files or [], payload=detail,
    )


class TestLoopGuards:
    def _engine(self, tmp_path, monkeypatch, roster):
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        store = Store(tmp_path / "state.db")
        ctl = ModelControl(roster, lms_bin="")
        eng = engine_mod.Engine(roster=roster, store=store, modelctl=ctl)
        monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _noop())
        monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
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

    def test_an_identical_rebuild_blocks_instead_of_buying_another_review(
        self, tmp_path, monkeypatch, roster
    ):
        """Run 3's chunk 1: three byte-identical builds while the prompt grew from
        638 to 1393 tokens of feedback. Reviews 2 and 3 read the same bytes twice."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        builds, reviews = {"n": 0}, {"n": 0}

        def fake_build(spec, goal, chunk, project, *a, **k):
            builds["n"] += 1
            project.write("x1.py", "def f():\n    return 1\n")  # identical every time
            return _fake_result("build", True, "wrote x1.py", files=["x1.py"])

        def fake_review(*a, **k):
            reviews["n"] += 1
            return _fake_result("review", True, "fix it")

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", False, "wrong answer"))
        monkeypatch.setattr(stages, "run_review", fake_review)

        run_id = self._drive(eng, roster, tmp_path)
        assert eng.store.chunks(run_id)[0].status == "blocked"
        assert builds["n"] == 2, "stop at the first repeat, not at max_build_attempts"
        assert reviews["n"] == 1, "the repeated bytes must not buy a second review"

    def test_a_rebuild_that_actually_changes_is_not_penalised(
        self, tmp_path, monkeypatch, roster
    ):
        """The load-bearing half: a model that IS responding to feedback must get
        its full attempt budget."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        builds = {"n": 0}

        def fake_build(spec, goal, chunk, project, *a, **k):
            builds["n"] += 1
            project.write("x1.py", f"def f():\n    return {builds['n']}\n")
            return _fake_result("build", True, "wrote x1.py", files=["x1.py"])

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", False, "wrong answer"))
        monkeypatch.setattr(stages, "run_review", lambda *a, **k: _fake_result("review", True, "fix it"))

        self._drive(eng, roster, tmp_path)
        assert builds["n"] == roster.max_build_attempts

    def test_each_retry_is_told_what_the_earlier_ones_already_tried(
        self, tmp_path, monkeypatch, roster
    ):
        """Run 3's chunk 3 cycled through three unrelated diagnoses, fixing one and
        revealing the next, because `diagnosis` was overwritten every pass."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        histories: list[list[str]] = []
        n = {"i": 0}

        def fake_build(spec, goal, chunk, project, research="", failure="", review="",
                       log_dir=None, contract=None, history=None):
            histories.append(list(history or []))
            n["i"] += 1
            project.write("x1.py", f"def f():\n    return {n['i']}\n")
            return _fake_result("build", True, "wrote x1.py", files=["x1.py"])

        reviews = iter(["cause A", "cause B", "cause C"])
        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", False, "wrong answer"))
        monkeypatch.setattr(stages, "run_review", lambda *a, **k: _fake_result("review", True, next(reviews)))

        self._drive(eng, roster, tmp_path)
        assert histories[0] == []
        assert histories[1] == ["cause A"]
        assert histories[2] == ["cause A", "cause B"], "attempt 3 must see both"

    def test_the_run_halts_once_the_failures_are_clearly_structural(
        self, tmp_path, monkeypatch, roster
    ):
        """All four of run 3's chunks blocked for the same reason; the last two cost
        ~15 minutes to prove a point already made."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        started: list[int] = []

        def fake_build(spec, goal, chunk, project, *a, **k):
            started.append(chunk.idx)
            project.write(chunk.module, f"def f():\n    return {len(started)}\n")
            return _fake_result("build", True, "wrote", files=[chunk.module])

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", False, "wrong answer"))
        monkeypatch.setattr(stages, "run_review", lambda *a, **k: _fake_result("review", True, "fix it"))

        run_id = self._drive(eng, roster, tmp_path, chunks=4)
        touched = sorted(set(started))
        assert touched == [1, 2], f"must stop after 2 consecutive blocks, touched {touched}"
        assert eng.store.get_run(run_id)["status"] == "failed"

    def test_a_run_that_seals_nothing_is_recorded_as_failed(
        self, tmp_path, monkeypatch, roster
    ):
        """Run 3 recorded `done` with 0 of 4 sealed, so the one field you read the
        next morning answered 'did it work' with yes."""
        lenient = Roster({**roster._data, "max_consecutive_blocks": 0})
        eng = self._engine(tmp_path, monkeypatch, lenient)

        def fake_build(spec, goal, chunk, project, *a, **k):
            project.write(chunk.module, "def f():\n    return 1\n")
            return _fake_result("build", True, "wrote", files=[chunk.module])

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", False, "wrong answer"))
        monkeypatch.setattr(stages, "run_review", lambda *a, **k: _fake_result("review", True, "fix it"))

        run_id = self._drive(eng, lenient, tmp_path, chunks=1)
        prog = eng.store.progress(run_id)
        assert prog["sealed"] == 0 and prog["blocked"] == 1
        assert eng.store.get_run(run_id)["status"] == "failed"

    def test_a_self_explanatory_failure_skips_the_reasoning_model(
        self, tmp_path, monkeypatch, roster
    ):
        eng = self._engine(tmp_path, monkeypatch, roster)
        reviews = {"n": 0}

        def fake_build(spec, goal, chunk, project, *a, **k):
            project.write("x1.py", f"def f():\n    return {reviews['n']}\n")
            return _fake_result("build", True, "wrote", files=["x1.py"])

        def counting_review(*a, **k):
            reviews["n"] += 1
            return _fake_result("review", True, "diagnosis")

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(
            stages, "run_validate",
            lambda *a, **k: _fake_result("validate", False, "E   fixture 'mocker' not found"),
        )
        monkeypatch.setattr(stages, "run_review", counting_review)

        self._drive(eng, roster, tmp_path)
        # REFINED AFTER RUNS 11-13, and deliberately not back to 0.
        #
        # The saving this test was written for is intact: the failure is skipped on
        # its first occurrence, so the reasoning model is not paid 60-160s to restate
        # a one-line pytest message. What changed is the END of the sequence. This
        # fake_build writes identical bytes every attempt, so the chunk stagnates --
        # and the old behaviour was to block it there having NEVER consulted the
        # reviewer. Runs 11, 12 and 13 all died in exactly that groove, and run 13
        # settles it: the gate said `add "from router import get_pancake_router_address"`
        # and the coder re-emitted the same file anyway. "Not responding to feedback"
        # presumes feedback was given; when review is skipped, it was not.
        #
        # So stagnation now buys ONE diagnosis before blocking, latched per chunk.
        # That is the cheapest lever left on an otherwise wasted chunk, and it is
        # the entire reason a reasoning model is in the roster.
        assert reviews["n"] == 1, (
            "skipped while the failure was fresh, spent once when the loop stopped moving"
        )

    def test_an_ambiguous_failure_still_earns_its_review(
        self, tmp_path, monkeypatch, roster
    ):
        eng = self._engine(tmp_path, monkeypatch, roster)
        reviews = {"n": 0}

        def fake_build(spec, goal, chunk, project, *a, **k):
            project.write("x1.py", f"def f():\n    return {reviews['n']}\n")
            return _fake_result("build", True, "wrote", files=["x1.py"])

        def counting_review(*a, **k):
            reviews["n"] += 1
            return _fake_result("review", True, "diagnosis")

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(
            stages, "run_validate",
            lambda *a, **k: _fake_result("validate", False, "E   assert 5 == 6"),
        )
        monkeypatch.setattr(stages, "run_review", counting_review)

        self._drive(eng, roster, tmp_path)
        assert reviews["n"] == roster.max_build_attempts

    def test_an_infeasible_review_ends_the_chunk_immediately(
        self, tmp_path, monkeypatch, roster
    ):
        """Three more builds cannot satisfy a requirement the contract forbids."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        builds = {"n": 0}

        def fake_build(spec, goal, chunk, project, *a, **k):
            builds["n"] += 1
            project.write("x1.py", f"def f():\n    return {builds['n']}\n")
            return _fake_result("build", True, "wrote", files=["x1.py"])

        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", False, "wrong answer"))
        monkeypatch.setattr(
            stages, "run_review",
            lambda *a, **k: _fake_result("review", True, "INFEASIBLE: needs secp256k1 signing"),
        )

        run_id = self._drive(eng, roster, tmp_path)
        assert builds["n"] == 1, "do not spend the remaining attempts on a verdict"
        assert eng.store.chunks(run_id)[0].status == "blocked"


async def _noop() -> float:
    return 0.0
