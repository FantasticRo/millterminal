#!/usr/bin/env python3
"""The `defi_live` contract: libraries, a host-scoped network jail, and facts.

Run 3 proved the `strict` contract cannot build a PancakeSwap swap -- it needs
keccak-256 (hashlib has NIST SHA3, which is a DIFFERENT function), ABI encoding,
and a live endpoint. This profile permits exactly that much and no more.

The tests that matter most here are the ones asserting what is still FORBIDDEN.
Widening a contract is easy to do by accident, and the whole value of the loop is
that an unattended run cannot reach further than you meant it to.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.config import Contract, Roster  # noqa: E402
from llt.sandbox import Project  # noqa: E402

ROSTER_PATH = Path(__file__).resolve().parent / "fixtures" / "roster.json"


@pytest.fixture
def project(tmp_path) -> Project:
    return Project("demo", root=tmp_path / "workspace")


@pytest.fixture
def defi() -> Contract:
    return Roster(dict(_raw(), contract_profile="defi_live")).contract


def _raw() -> dict:
    import json
    return json.loads(ROSTER_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# profiles
# ---------------------------------------------------------------------------

class TestContractProfiles:
    def test_the_shipped_default_is_defi_live_by_choice(self):
        """Set 2026-08-08 on the owner's instruction: BSC/PancakeSwap integration is
        what this machine is pointed at. Run 5 defaulted to `strict`, the planner
        correctly refused the goal in 4.1s, and the contract that would have allowed
        it was already in this file, unselected.

        This is a deliberate loosening, so it is asserted rather than assumed -- if
        it ever changes back it should be because someone decided to.
        """
        c = Roster.load(ROSTER_PATH).contract
        assert c.name == "defi_live"

    def test_strict_is_still_available_and_still_strict(self):
        """The load-bearing half. `strict` is what makes an unattended overnight run
        safe to leave, and it has to remain one word away and genuinely strict."""
        c = Roster(dict(_raw(), contract_profile="strict")).contract
        assert c.allow_imports == frozenset()
        assert c.allow_network is False
        assert c.require_known_addresses is False

    def test_an_unknown_profile_fails_loudly(self):
        with pytest.raises(KeyError, match="unknown contract profile"):
            Roster(dict(_raw(), contract_profile="nope"))

    def test_the_env_var_selects_a_profile(self, monkeypatch):
        monkeypatch.setenv("LLT_CONTRACT", "defi_live")
        assert Roster.load(ROSTER_PATH).contract.name == "defi_live"

    def test_switching_profile_moves_the_prompt_too(self, defi):
        """The gate and the prompt are rendered from the same object, so they
        cannot disagree about what is allowed."""
        assert "eth_utils" in defi.rules_text()
        assert "Standard library ONLY" not in defi.rules_text()


# ---------------------------------------------------------------------------
# the libraries have to actually exist
# ---------------------------------------------------------------------------

class TestDependenciesAreReal:
    def test_every_allowed_import_is_installed(self, defi):
        """The gate allowing an import the interpreter lacks is the worst of both
        worlds: validation passes the scan, then pytest dies on ModuleNotFoundError
        and three build attempts are spent on it.

        This caught a real one: `pip install eth-utils` alone is not enough --
        eth-hash ships with NO hashing backend, so eth_utils.keccak raises ImportError
        until `eth-hash[pycryptodome]` is installed.
        """
        missing = [m for m in sorted(defi.allow_imports) if not importlib.util.find_spec(m)]
        assert not missing, (
            f"{missing} allowed by the contract but not installed in {sys.executable}. "
            f"Run: pip install eth-utils eth-abi 'eth-hash[pycryptodome]'"
        )

    def test_keccak_actually_works_and_is_not_sha3(self):
        """The distinction that makes the strict contract unable to build this goal."""
        import hashlib

        from eth_utils import keccak

        assert keccak(text="")[:4].hex() != hashlib.sha3_256(b"").hexdigest()[:8]
        # The canonical PancakeSwap V2 swap selector.
        sig = "swapExactTokensForTokens(uint256,uint256,address[],address,uint256)"
        assert keccak(text=sig)[:4].hex() == "38ed1739"
        assert keccak(text="approve(address,uint256)")[:4].hex() == "095ea7b3"

    def test_signing_is_deliberately_out_of_scope(self, defi):
        """eth_account is absent on purpose. Run 3's sign.py returned half the
        caller's private key as a 'signature'; the answer is to keep key handling
        away from a 7B coder, not to gate it harder."""
        assert "eth_account" not in defi.allow_imports
        assert "web3" not in defi.allow_imports


# ---------------------------------------------------------------------------
# the host-scoped network jail
# ---------------------------------------------------------------------------

class TestHostAllowlist:
    ALLOWED = "bsc-dataseed.binance.org"

    def _contract(self, **kw):
        return Contract(
            allow_network=True, network_allowlist=(self.ALLOWED,), **kw
        )

    def test_a_host_outside_the_allowlist_is_refused(self, project):
        """'Can reach the BSC RPC' and 'can reach the whole internet' are very
        different permissions to hand code a 7B model wrote."""
        project.write("m.py", "def f():\n    return 1\n")
        project.write(
            "tests/test_m.py",
            "import socket\nimport pytest\n\n"
            "def test_blocked():\n"
            "    with pytest.raises(OSError) as e:\n"
            "        socket.getaddrinfo('evil.example.com', 80)\n"
            "    assert 'may only reach' in str(e.value)\n"
            "    assert True\n",
        )
        rc, out, _ = stages._run_pytest(project, self._contract())
        assert rc == 0, out

    def test_a_raw_ip_dial_is_refused_too(self, project):
        """DNS is not the only way out: connect() to a literal address never
        resolves anything, so the block has to sit there as well."""
        project.write("m.py", "def f():\n    return 1\n")
        project.write(
            "tests/test_m.py",
            "import socket\nimport pytest\n\n"
            "def test_blocked_ip():\n"
            "    s = socket.socket()\n"
            "    with pytest.raises(OSError) as e:\n"
            "        s.connect(('93.184.216.34', 80))\n"
            "    assert 'may only reach' in str(e.value)\n"
            "    assert True\n",
        )
        rc, out, _ = stages._run_pytest(project, self._contract())
        assert rc == 0, out

    def test_an_allowlisted_host_is_not_refused(self, project):
        """The load-bearing half. Asserted without requiring the network to be up:
        a DNS failure offline is fine, a NetworkBlocked refusal is not."""
        project.write("m.py", "def f():\n    return 1\n")
        project.write(
            "tests/test_m.py",
            "import socket\n\n"
            "def test_allowed():\n"
            f"    try:\n"
            f"        socket.getaddrinfo({self.ALLOWED!r}, 443)\n"
            f"    except OSError as e:\n"
            f"        assert 'may only reach' not in str(e), 'allowlisted host was blocked'\n"
            "    assert True\n",
        )
        rc, out, _ = stages._run_pytest(project, self._contract())
        assert rc == 0, out

    def test_subdomains_of_an_allowed_host_are_allowed(self):
        c = Contract(allow_network=True, network_allowlist=("ankr.com",))
        src = stages._sitecustomize_for(c)
        assert src is not None and "ankr.com" in src

    def test_the_strict_profile_still_denies_everything(self, project):
        project.write("m.py", "def f():\n    return 1\n")
        project.write(
            "tests/test_m.py",
            "import socket\nimport pytest\n\n"
            "def test_blocked():\n"
            "    with pytest.raises(OSError) as e:\n"
            "        socket.getaddrinfo('bsc-dataseed.binance.org', 443)\n"
            "    assert 'disabled' in str(e.value)\n"
            "    assert True\n",
        )
        rc, out, _ = stages._run_pytest(project, Contract())
        assert rc == 0, out

    def test_an_empty_allowlist_means_anywhere_and_is_not_silent(self, defi):
        """Documented rather than prevented -- but the shipped profile must not
        be the open one."""
        assert stages._sitecustomize_for(Contract(allow_network=True)) is None
        assert defi.network_allowlist, "the shipped defi profile must scope its network"


# ---------------------------------------------------------------------------
# reference facts
# ---------------------------------------------------------------------------

class TestFeasibilityCriteriaFollowTheContract:
    """Run 9: refused `build a swap function for pancakeswap on bnb chain` under
    `defi_live`, the profile written for that exact goal.

    The plan prompt listed the permitted packages and hosts, then six lines later
    asserted -- in hardcoded, strict-flavoured text -- that "a goal needing a live
    network service, a third-party package, or cryptography the standard library
    does not contain cannot be built here". The planner resolved the contradiction
    by refusing, which is the reasonable reading of a self-contradictory prompt.

    That paragraph is derived from the contract now. These tests exist so it can
    never drift out of agreement with the rules again.
    """

    def test_a_permissive_contract_never_claims_packages_are_impossible(self, defi):
        """The exact contradiction run 9 was sent."""
        text = defi.feasibility_text()
        assert "NOT automatically impossible" in text
        assert "cannot be built here" not in text
        for pkg in ("eth_utils", "eth_abi"):
            assert pkg in text, "the planner must be told what it actually has"

    def test_a_permissive_contract_advertises_its_network(self, defi):
        assert "make real network calls" in defi.feasibility_text()
        assert "bsc-dataseed.binance.org" in defi.feasibility_text()

    def test_the_strict_contract_still_states_the_real_limits(self):
        c = Roster(dict(_raw(), contract_profile="strict")).contract
        text = c.feasibility_text()
        assert "standard library and nothing else" in text
        assert "NOT keccak" in text, "the SHA3/keccak trap must survive"
        assert "NOT automatically impossible" not in text

    def test_out_of_scope_is_framed_as_scope_not_impossibility(self, defi):
        """Run 9's stated reason was 'requires cryptographic signing'. True, and
        irrelevant: the calldata, the quote and the unsigned tx are all buildable."""
        text = defi.feasibility_text()
        assert "do not treat their absence as making the goal impossible" in text
        assert "UNSIGNED" in text

    def test_every_contract_prefers_planning_to_refusing(self, defi):
        for c in (defi, Roster(dict(_raw(), contract_profile="strict")).contract):
            assert "PREFER PLANNING OVER REFUSING" in c.feasibility_text()
            assert "ONLY if NOTHING useful can be built" in c.feasibility_text()

    def test_the_prompt_renders_without_the_old_hardcoded_claim(self, defi):
        prompt = stages.PLAN_PROMPT.format(
            goal="g", rules=defi.rules_text(), feasibility=defi.feasibility_text()
        )
        assert "cannot be built here" not in prompt


class TestForceOverridesARefusal:
    """A planner that can refuse will sometimes refuse wrongly. When it does there
    has to be a way past that is not 'edit the prompt'."""

    def _refusing_call(self, monkeypatch):
        monkeypatch.setattr(
            stages, "call",
            lambda *a, **k: stages.LLMResult(
                text='{"infeasible": "requires secp256k1 signing"}',
                seconds=1.0, model="fake", role="extract",
            ),
        )

    def test_a_refusal_is_honoured_by_default(self, monkeypatch):
        self._refusing_call(monkeypatch)
        spec = stages.StageSpec(name="plan", model="fake", role="extract")
        r = stages.run_plan(spec, "goal", None, Contract(), True)
        assert not r.ok and r.payload == "infeasible"

    def test_force_makes_the_planner_decompose_anyway(self, monkeypatch):
        """With the verdict disabled the planner is told not to refuse, and a stray
        refusal is no longer treated as one."""
        self._refusing_call(monkeypatch)
        spec = stages.StageSpec(name="plan", model="fake", role="extract")
        r = stages.run_plan(spec, "goal", None, Contract(), False)
        assert r.payload != "infeasible"

    def test_force_changes_what_the_planner_is_asked(self, monkeypatch):
        seen = {}

        def capture(spec, prompt, **k):
            seen["p"] = prompt
            return stages.LLMResult(text="[]", seconds=1.0, model="m", role="extract")

        monkeypatch.setattr(stages, "call", capture)
        spec = stages.StageSpec(name="plan", model="fake", role="extract")
        stages.run_plan(spec, "goal", None, Contract(), False)
        assert "Do not refuse it" in seen["p"]
        assert "already decided it is worth attempting" in seen["p"]

    def test_the_env_var_forces_it_too(self, monkeypatch):
        monkeypatch.setenv("LLT_FORCE", "1")
        assert Roster.load(ROSTER_PATH).allow_infeasible_verdict is False
        monkeypatch.setenv("LLT_FORCE", "0")
        assert Roster.load(ROSTER_PATH).allow_infeasible_verdict is True

    def test_forcing_does_not_weaken_any_gate(self, defi):
        """--force overrides the planner's OPINION, never the deterministic gate.
        If that ever changes, the loop stops being worth running unattended."""
        assert defi.require_known_addresses
        assert defi.min_assertions == 2


class TestReferenceFacts:
    def test_facts_reach_the_builder(self, defi):
        prompt = stages.BUILD_PROMPT.format(
            goal="g", name="n", spec="s", acceptance="a", module="m.py",
            test_path="tests/test_m.py", research="r", existing="e", feedback="",
            rules=defi.rules_text(), facts=defi.facts_text(),
        )
        assert "0x10ED43C6E978F3EBC75B53D8A95068378D12E765" in prompt
        assert "38ed1739" in prompt

    def test_facts_reach_research_too(self, defi, project):
        """Research feeds the builder, so bad notes in means wrong code out."""
        prompt = stages.RESEARCH_PROMPT.format(
            goal="g", name="n", spec="s", acceptance="a",
            existing="e", facts=defi.facts_text(),
        )
        assert "VERIFIED CONSTANTS" in prompt

    def test_an_address_stated_as_a_fact_is_trusted_by_the_gate(self, defi, project):
        """Single source of truth: handing the model an address in the prompt and
        then refusing it in the gate would make correct work impossible."""
        router = "0x10ED43C6E978F3EBC75B53D8A95068378D12E765"
        assert router.lower() in defi.known_addresses
        project.write("m.py", f"ROUTER = '{router}'\n")
        assert stages._fabrication_scan(project, defi) == []

    def test_an_address_NOT_in_the_facts_is_refused_under_this_profile(self, defi, project):
        """require_known_addresses is on here, so the run-3 class of defect -- a
        real-looking address that is the WRONG address -- is finally caught."""
        assert defi.require_known_addresses
        typo = "0x25d398326f99059fF775485246999027B3197955"  # real USDT, one digit changed
        assert stages._fabricated_address(typo) is None, "structure cannot see it"
        project.write("m.py", f"USDT = '{typo}'\n")
        assert stages._fabrication_scan(project, defi) != []

    def test_the_facts_carry_their_unverified_provenance(self, defi):
        """These addresses are model-recalled, not human-checked. For a DeFi toolkit
        that distinction has to survive into the prompt, not just the JSON comments."""
        joined = " ".join(defi.reference_facts).lower()
        assert "unverified" in joined

    def test_strict_ships_with_no_facts_and_no_trusted_addresses(self):
        c = Roster(dict(_raw(), contract_profile="strict")).contract
        assert c.reference_facts == ()
        assert c.known_addresses == frozenset()
