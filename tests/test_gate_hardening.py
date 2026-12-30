#!/usr/bin/env python3
"""Gate hardening driven by what run 2 actually produced.

Run 2's goal was a PancakeSwap swap helper. It sealed three chunks. One of them,
`pair_get.py`, contained this::

    supported_pairs = {('WBNB','USDT'): '0x1234567890abcdef1234567890abcdef12345678'}

That address is invented. The *same model*, in a sibling file, wrote the genuine
PancakeSwap router, WBNB and USDT addresses -- so it gets constants right where it
knows them and makes them up where it does not. The generated test then asserted the
invented value, which is what let the chunk seal.

The stub scan cannot catch this. The function is fully implemented, returns a real
value, and raises properly on bad input; nothing about its *shape* is wrong. Only the
constant is a lie, and for a DeFi toolkit a wrong address is worse than a missing one
-- it passes tests and reaches production.

The second half of this file covers the per-stage timeout added after two reviews
burned 558s and 568s producing no output at all.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import llm, stages  # noqa: E402
from llt.config import Roster, StageSpec  # noqa: E402
from llt.sandbox import Project  # noqa: E402


@pytest.fixture
def project(tmp_path) -> Project:
    return Project("demo", root=tmp_path / "workspace")


@pytest.fixture
def roster() -> Roster:
    return Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")


# Genuine, checkable addresses. Three of these are the ones run 2 got RIGHT.
REAL_ADDRESSES = [
    "0x10ED43C6E978F3EBC75B53D8A95068378D12E765",  # PancakeSwap V2 router, BSC
    "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c",  # WBNB
    "0x55d398326f99059fF775485246999027B3197955",  # USDT on BSC
    "0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D",  # Uniswap V2 router, mainnet
    "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",  # WETH
]

FAKE_ADDRESSES = [
    "0x1234567890abcdef1234567890abcdef12345678",  # the one run 2 actually sealed
    "0x0000000000000000000000000000000000000000",
    "0xffffffffffffffffffffffffffffffffffffffff",
    "0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
    "0xAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "0xabcdefabcdefabcdefabcdefabcdefabcdefabcd",
]

FAKE_MODULE = (
    "def get_pair(a, b):\n"
    "    pairs = {('WBNB', 'USDT'): '0x1234567890abcdef1234567890abcdef12345678'}\n"
    "    key = tuple(sorted((a, b)))\n"
    "    if key not in pairs:\n"
    "        raise ValueError('unsupported pair')\n"
    "    return pairs[key]\n"
)

FAKE_TEST = (
    "from pair_get import get_pair\n"
    "\n"
    "def test_pair():\n"
    "    assert get_pair('WBNB', 'USDT') == "
    "'0x1234567890abcdef1234567890abcdef12345678'\n"
)

REAL_MODULE = (
    "ROUTER = '0x10ED43C6E978F3EBC75B53D8A95068378D12E765'\n"
    "WBNB = '0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c'\n"
    "\n"
    "def router():\n"
    "    return ROUTER\n"
)

REAL_TEST = (
    "from swap_init import router\n"
    "\n"
    "def test_router():\n"
    "    assert router().startswith('0x10ED')\n"
    "    assert len(router()) == 42\n"
)


class TestFabricatedConstants:
    @pytest.mark.parametrize("addr", FAKE_ADDRESSES)
    def test_invented_addresses_are_flagged(self, addr):
        assert stages._fabricated_address(addr) is not None, addr

    @pytest.mark.parametrize("addr", REAL_ADDRESSES)
    def test_real_addresses_are_never_flagged(self, addr):
        """The load-bearing half: a false positive here blocks correct work."""
        assert stages._fabricated_address(addr) is None, addr

    def test_validation_rejects_the_exact_code_run_2_sealed(self, project):
        project.write("pair_get.py", FAKE_MODULE)
        project.write("tests/test_pair_get.py", FAKE_TEST)
        r = stages.run_validate(project)
        assert not r.ok, "this sealed in run 2 and must never seal again"
        assert "invented" in r.detail
        assert "0x1234567890" in r.detail, "must name the offending constant"

    def test_a_module_of_genuine_addresses_still_seals(self, project):
        project.write("swap_init.py", REAL_MODULE)
        project.write("tests/test_swap_init.py", REAL_TEST)
        r = stages.run_validate(project)
        assert r.ok, r.detail

    def test_fakes_hidden_in_tests_are_caught_too(self, project):
        """The generated test is what makes a fabricated constant look verified, so
        scanning only non-test source would miss half the problem."""
        project.write("ok.py", "def f():\n    return 1\n")
        project.write(
            "tests/test_ok.py",
            "from ok import f\n"
            "\n"
            "ADDR = '0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef'\n"
            "\n"
            "def test_f():\n"
            "    assert f() == 1\n",
        )
        assert not stages.run_validate(project).ok

    def test_the_scan_reports_file_and_line(self, project):
        project.write("pair_get.py", FAKE_MODULE)
        problems = stages._fabrication_scan(project)
        assert problems and problems[0].startswith("pair_get.py:2")

    def test_quarantined_files_are_not_scanned(self, project):
        """A blocked chunk's fake address must not keep failing later chunks."""
        project.write("pair_get.py", FAKE_MODULE)
        project.quarantine(["pair_get.py"])
        assert stages._fabrication_scan(project) == []


class TestStageTimeout:
    def test_review_carries_a_measured_cap(self, roster):
        """Run 2: useful reviews finished in 51-179s; two runaways hit 558s and 568s
        and returned nothing. The cap sits above the worst useful one."""
        t = roster.stage("review").timeout_s
        assert t is not None, "review must be capped"
        assert 180 <= t <= 400, f"cap {t}s is outside the measured band"

    def test_a_stage_cap_overrides_the_model_class_budget(self, monkeypatch):
        captured: dict = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            captured["caller_timeout"] = kw.get("timeout")
            return subprocess.CompletedProcess(cmd, 0, "answer", "")

        monkeypatch.setattr(
            llm, "_budget",
            lambda r, m: {"generation_s": 900, "load_s": 240,
                          "caller_timeout_s": 1170, "caller_grace_s": 30},
        )
        monkeypatch.setattr(llm.subprocess, "run", fake_run)
        # These pin the helper route, which is opt-in since the built-in client.
        monkeypatch.setenv("LOCAL_LLM_PATH", "helper.py")
        monkeypatch.delenv("LLT_STREAM_BACKEND", raising=False)

        llm.call(StageSpec("review", "deepseek-r1-distill-qwen-14b", "reason", timeout_s=240),
                 "prompt")

        cmd = captured["cmd"]
        assert "--timeout" in cmd
        assert cmd[cmd.index("--timeout") + 1] == "240", "stage cap was ignored"
        # local_llm must still be the first to give up, so its own row says
        # 'timeout' rather than being reconciled as 'aborted' from a kill above.
        assert captured["caller_timeout"] > 240
        assert captured["caller_timeout"] < 1170

    def test_no_cap_leaves_the_class_budget_alone(self, monkeypatch):
        captured: dict = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            captured["caller_timeout"] = kw.get("timeout")
            return subprocess.CompletedProcess(cmd, 0, "answer", "")

        monkeypatch.setattr(
            llm, "_budget",
            lambda r, m: {"generation_s": 900, "load_s": 240,
                          "caller_timeout_s": 1170, "caller_grace_s": 30},
        )
        monkeypatch.setattr(llm.subprocess, "run", fake_run)
        # These pin the helper route, which is opt-in since the built-in client.
        monkeypatch.setenv("LOCAL_LLM_PATH", "helper.py")
        monkeypatch.delenv("LLT_STREAM_BACKEND", raising=False)

        llm.call(StageSpec("review", "deepseek-r1-distill-qwen-14b", "reason"), "prompt")

        cmd = captured["cmd"]
        assert cmd[cmd.index("--timeout") + 1] == "900"
        assert captured["caller_timeout"] == 1170


class TestNonPythonSecretReturnTaint:
    """The unshielded regex flagged `new NetworkCredential(..., password ?? ...)`."""

    @staticmethod
    def _scan(tmp_path, body: str):
        from llt.gates_python import _secret_leak_scan
        from llt.lang import CSHARP_PROFILE

        (tmp_path / "Proxy.cs").write_text(body, encoding="utf-8")
        proj = Project("cs", root=tmp_path, direct=True,
                       allow_globs=("Proxy.cs",), profile=CSHARP_PROFILE)
        return _secret_leak_scan(proj)

    def test_call_shielded_credential_construction_is_clean(self, tmp_path):
        src = (
            "class ProxyHttpClientFactory {\n"
            "  static NetworkCredential ParseProxyCredentials(string rawUserName, string password) {\n"
            "    var domain = \"\"; var userName = rawUserName;\n"
            "    return new NetworkCredential(domain, userName, password ?? string.Empty);\n"
            "  }\n}\n"
        )
        assert self._scan(tmp_path, src) == []

    def test_bare_return_still_flagged(self, tmp_path):
        src = "class A { string F(string password) {\n return password;\n } }\n"
        assert len(self._scan(tmp_path, src)) == 1

    def test_interpolated_return_still_flagged(self, tmp_path):
        src = 'class A { string F(string api_key) {\n return $"Bearer {api_key}";\n } }\n'
        assert len(self._scan(tmp_path, src)) == 1
