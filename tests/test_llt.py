#!/usr/bin/env python3
"""Tests for the parts that must not be wrong.

The bias here is deliberate: the sandbox jail and the validation gate get the most
coverage, because they are the two things standing between "an unattended local
model wrote some code" and "an unattended local model wrote some code somewhere it
shouldn't, and we believed it worked".
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.widgets import Static

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.config import Roster  # noqa: E402
from llt.modelctl import ModelControl  # noqa: E402
from llt.sandbox import Project, SandboxViolation, slug  # noqa: E402
from llt.state import Store  # noqa: E402


@pytest.fixture
def project(tmp_path) -> Project:
    return Project("demo", root=tmp_path / "workspace")


@pytest.fixture
def roster() -> Roster:
    return Roster.load(Path(__file__).resolve().parent / "fixtures" / "roster.json")


@pytest.fixture
def shared_roster() -> Roster:
    """The live roster with exclusive residency turned OFF.

    Exclusivity is a policy and it outranks the MiB, so on the real roster
    `fits_together` answers "no" to every pair without doing any arithmetic. The
    arithmetic is still what a small-model roster runs on, and it is still what
    decides whether the exclusive rule is buying anything, so it keeps its own
    coverage here rather than becoming untestable.
    """
    data = json.loads(
        (Path(__file__).resolve().parent / "fixtures" / "roster.json").read_text(encoding="utf-8")
    )
    data["vram"] = {**data["vram"], "exclusive_residency": False}
    return Roster(data)


# ---------------------------------------------------------------------------
# the jail
# ---------------------------------------------------------------------------

class TestSandbox:
    def test_writes_land_inside_the_project(self, project):
        rec = project.write("thing.py", "x = 1")
        assert rec.path.is_relative_to(project.root)
        assert project.read("thing.py").strip() == "x = 1"

    @pytest.mark.parametrize(
        "bad",
        [
            "../escape.py",
            "../../db.py",
            "a/../../../etc/passwd",
            "tests/../../outside.py",
        ],
    )
    def test_traversal_is_refused(self, project, bad):
        with pytest.raises(SandboxViolation):
            project.write(bad, "pwned = True")

    def test_absolute_paths_are_refused(self, project, tmp_path):
        target = (tmp_path / "elsewhere.py").resolve()
        with pytest.raises(SandboxViolation):
            project.write(str(target), "pwned = True")
        assert not target.exists()

    def test_absolute_path_inside_the_project_is_that_file(self, project):
        target = project.root / "pkg" / "mod.py"
        assert project.resolve(str(target)) == target
        assert project.write(str(target), "y = 2").rel == "pkg/mod.py"

    def test_windows_style_traversal_is_refused(self, project):
        with pytest.raises(SandboxViolation):
            project.write(r"..\..\db.py", "pwned = True")

    @pytest.mark.parametrize("bad", ["run.ps1", "hook.bat", "evil.pth", "id.pem"])
    def test_executable_and_secret_suffixes_are_refused(self, project, bad):
        with pytest.raises(SandboxViolation):
            project.write(bad, "whatever")

    def test_nested_paths_are_allowed(self, project):
        rec = project.write("pkg/sub/mod.py", "y = 2")
        assert rec.rel == "pkg/sub/mod.py"

    def test_is_inside_agrees_with_write(self, project):
        assert project.is_inside("ok.py")
        assert not project.is_inside("../nope.py")

    def test_slug_never_produces_a_traversal(self):
        assert slug("../../etc/passwd") == "etc-passwd"
        assert slug("") == "project"
        assert "/" not in slug("a/b/c") and "\\" not in slug(r"a\b")

    def test_project_name_cannot_escape_workspace(self, tmp_path):
        p = Project("../../escape", root=tmp_path / "workspace")
        assert p.root.is_relative_to((tmp_path / "workspace").resolve())


# ---------------------------------------------------------------------------
# the gate
# ---------------------------------------------------------------------------

GOOD_MODULE = '''
def add(a, b):
    """Add two numbers."""
    return a + b


def divide(a, b):
    if b == 0:
        raise ZeroDivisionError("b must be non-zero")
    return a / b
'''

GOOD_TEST = '''
from calc import add, divide
import pytest


def test_add():
    assert add(2, 3) == 5


def test_divide_guards_zero():
    with pytest.raises(ZeroDivisionError):
        divide(1, 0)
'''


class TestValidate:
    def test_a_real_module_with_passing_tests_is_sealed(self, project):
        project.write("calc.py", GOOD_MODULE)
        project.write("tests/test_calc.py", GOOD_TEST)
        r = stages.run_validate(project)
        assert r.ok, r.detail
        assert "passed" in r.detail

    def test_syntax_errors_fail_before_pytest_runs(self, project):
        project.write("broken.py", "def f(:\n    pass")
        project.write("tests/test_x.py", "def test_ok():\n    assert True")
        r = stages.run_validate(project)
        assert not r.ok
        assert "does not compile" in r.detail

    def test_a_failing_test_fails_validation(self, project):
        project.write("calc.py", "def add(a, b):\n    return a - b\n")
        project.write(
            "tests/test_calc.py",
            "from calc import add\n\ndef test_add():\n"
            "    assert add(2, 3) == 5\n    assert add(0, 1) == 1\n",
        )
        r = stages.run_validate(project)
        assert not r.ok
        assert "pytest exited" in r.detail

    def test_no_tests_is_a_failure_not_a_pass(self, project):
        """A module with no tests must never seal: 'nothing failed' is not 'it works'."""
        project.write("calc.py", GOOD_MODULE)
        r = stages.run_validate(project)
        assert not r.ok
        assert "collected no tests" in r.detail

    @pytest.mark.parametrize(
        "body",
        [
            "def swap(a, b):\n    return {'status': 'success'}\n",
            "def swap(a, b):\n    pass\n",
            "def swap(a, b):\n    ...\n",
            "def swap(a, b):\n    return None\n",
            'def swap(a, b):\n    """Do the swap."""\n    return {"result": "ok"}\n',
        ],
    )
    def test_placeholder_bodies_are_rejected(self, project, body):
        """Chelpers finding #1: a model that cannot implement something returns a
        plausible success rather than admitting it. That must never seal."""
        project.write("swap.py", body)
        project.write("tests/test_swap.py", "from swap import swap\n\ndef test_swap():\n    r = swap(1, 2)\n    assert r is not None\n    assert r != 0\n")
        r = stages.run_validate(project)
        assert not r.ok
        assert "placeholder" in r.detail

    @pytest.mark.parametrize(
        "body",
        [
            "def swap(a, b):\n    raise NotImplementedError('needs eth-account')\n",
            "def total(self):\n    return self._total\n",
            "def ok():\n    return True\n",
            "def _private():\n    pass\n",
            "from html.parser import HTMLParser\nclass P(HTMLParser):\n    def handle_startendtag(self, tag, attrs):\n        return None\n",
            "from html.parser import HTMLParser\nclass P(HTMLParser):\n    def handle_comment(self, data):\n        pass\n",
        ],
    )
    def test_legitimate_short_bodies_are_not_flagged(self, project, body):
        project.write("swap.py", body)
        assert stages._stub_scan(project) == []

    def test_validate_consults_no_model(self, project, monkeypatch):
        """The gate must be deterministic. If it ever calls a model, this fails."""
        def explode(*a, **k):
            raise AssertionError("validate called a model")

        monkeypatch.setattr(stages, "call", explode)
        project.write("calc.py", GOOD_MODULE)
        project.write("tests/test_calc.py", GOOD_TEST)
        assert stages.run_validate(project).ok

    def test_infinite_loop_is_killed_not_waited_on(self, project, monkeypatch):
        monkeypatch.setattr(stages, "PYTEST_TIMEOUT_S", 5)
        project.write("spin.py", "def spin():\n    while True:\n        pass\n")
        project.write(
            "tests/test_spin.py",
            "from spin import spin\n\ndef test_spin():\n"
            "    assert spin() is None\n    assert True\n",
        )
        r = stages.run_validate(project)
        assert not r.ok
        assert "exceeded" in r.detail or "pytest exited" in r.detail


# ---------------------------------------------------------------------------
# the build-output protocol
# ---------------------------------------------------------------------------

class TestParseFiles:
    def test_parses_two_sections(self):
        out = stages.parse_files(
            "=== FILE: calc.py ===\nx = 1\n"
            "=== FILE: tests/test_calc.py ===\ny = 2\n"
            "=== END ==="
        )
        assert set(out) == {"calc.py", "tests/test_calc.py"}
        assert out["calc.py"].strip() == "x = 1"
        assert out["tests/test_calc.py"].strip() == "y = 2"

    def test_strips_stray_code_fences(self):
        out = stages.parse_files("=== FILE: a.py ===\n```python\nx = 1\n```\n=== END ===")
        assert out["a.py"].strip() == "x = 1"

    def test_backslash_paths_are_normalised(self):
        out = stages.parse_files("=== FILE: tests\\test_a.py ===\nx = 1\n=== END ===")
        assert "tests/test_a.py" in out

    def test_prose_without_sections_yields_nothing(self):
        assert stages.parse_files("Sure! Here is the code you asked for.") == {}

    def test_commented_delimiters_inside_a_fence_still_parse(self):
        """Run 1, chunk 1: the coder wrapped everything in ```python and commented
        the delimiters so the block stayed valid Python. A strict ^=== anchor found
        nothing, discarded a good module, and burned all three build attempts."""
        out = stages.parse_files(
            "```python\n"
            "# === FILE: token_amounts.py ===\n"
            "from decimal import Decimal\n\n"
            "def parse(s):\n    return Decimal(s)\n"
            "# === FILE: tests/test_token_amounts.py ===\n"
            "from token_amounts import parse\n\n"
            "def test_parse():\n    assert parse('1') == 1\n"
            "# === END ===\n"
            "```"
        )
        assert set(out) == {"token_amounts.py", "tests/test_token_amounts.py"}
        assert "from decimal import Decimal" in out["token_amounts.py"]
        assert "```" not in out["token_amounts.py"]

    def test_indented_delimiters_parse(self):
        out = stages.parse_files("   === FILE: a.py ===\nx = 1\n   === END ===")
        assert out["a.py"].strip() == "x = 1"

    def test_fenced_blocks_named_by_comment_are_recovered(self):
        """2026-08-09, the `router.py` chunk: the builder dropped the delimiters
        entirely and used one ```python fence per file with the path as a leading
        comment -- while still emitting `=== END ===`, so it had read the format
        block. Three attempts, all discarded, chunk blocked, and the code inside
        the fences was correct. Both coder-7b and coder-14b did it."""
        out = stages.parse_files(
            "```python\n"
            "# router.py\n\n"
            "def get_router_address() -> str:\n"
            "    return '0x10ED43C6E978F3EBC75B53D8A95068378D12E765'\n"
            "```\n\n"
            "```python\n"
            "# tests/test_router.py\n\n"
            "from router import get_router_address\n\n"
            "def test_value():\n    assert get_router_address().startswith('0x')\n"
            "```\n\n"
            "=== END ===\n"
        )
        assert set(out) == {"router.py", "tests/test_router.py"}
        assert out["router.py"].startswith("def get_router_address")
        assert "```" not in out["router.py"]
        assert "# router.py" not in out["router.py"]

    def test_unnamed_fences_map_onto_the_expected_paths(self):
        """No filename comments, but two fences and two expected files, and only
        one of them is recognisably a test. That is enough to assign them."""
        out = stages.parse_files(
            "```python\ndef f():\n    return 1\n```\n"
            "```python\nimport pytest\nfrom m import f\n\ndef test_f():\n    assert f() == 1\n```\n",
            expect=["m.py", "tests/test_m.py"],
        )
        assert set(out) == {"m.py", "tests/test_m.py"}
        assert "def test_f" in out["tests/test_m.py"]
        assert "def test_f" not in out["m.py"]

    def test_unnamed_fences_are_refused_when_the_shape_is_ambiguous(self):
        """The guess has to be certain or not made at all. Writing a test file's
        contents into the module the next chunk imports is worse than the honest
        build failure it would replace."""
        two_tests = (
            "```python\nimport pytest\n\ndef test_a():\n    assert True\n```\n"
            "```python\nimport pytest\n\ndef test_b():\n    assert True\n```\n"
        )
        assert stages.parse_files(two_tests, expect=["m.py", "tests/test_m.py"]) == {}
        # Right shape, but no expectation to map onto.
        assert stages.parse_files(
            "```python\ndef f():\n    return 1\n```\n"
            "```python\ndef test_f():\n    assert True\n```\n"
        ) == {}
        # More fences than files asked for: one of them is something else.
        assert stages.parse_files(
            "```python\ndef f():\n    return 1\n```\n"
            "```python\ndef test_f():\n    assert True\n```\n"
            "```text\nnotes\n```\n",
            expect=["m.py", "tests/test_m.py"],
        ) == {}

    def test_single_expected_file_recovers_one_whole_reply_fence(self):
        out = stages.parse_files(
            "```csharp\nusing System;\npublic static class TextRules { }\n```\n",
            expect=["src/TextRules.cs"],
        )
        assert out == {"src/TextRules.cs": "using System;\npublic static class TextRules { }\n"}
        # Prose + fence is NOT a pure fenced file reply and stays refused when unnamed.
        assert stages.parse_files(
            "Here is an example snippet:\n```csharp\nint x = 1;\n```\n",
            expect=["src/TextRules.cs"],
        ) == {}

    def test_recovery_never_fires_when_the_delimiters_are_present(self):
        """Belt and braces: a well-formed answer that also contains fences must be
        parsed by the delimiters, never by the fallback."""
        out = stages.parse_files(
            "=== FILE: a.py ===\n```python\nx = 1\n```\n"
            "=== FILE: tests/test_a.py ===\n```python\ndef test_x():\n    assert True\n```\n"
            "=== END ===",
            expect=["a.py", "tests/test_a.py"],
        )
        assert set(out) == {"a.py", "tests/test_a.py"}
        assert out["a.py"].strip() == "x = 1"


class TestBuildFeedback:
    """A rejected FORMAT is not a failed VALIDATION, and the retry must say so."""

    @staticmethod
    def _sent(monkeypatch, project, failure):
        """Run one build against a stubbed model and return what it was sent."""
        seen: dict[str, object] = {}

        def fake_call(spec, prompt, **kw):
            seen["prompt"] = prompt
            seen["system"] = kw.get("system")
            return stages.LLMResult(text="", role="codegen", model="m", seconds=0.1)

        monkeypatch.setattr(stages, "call", fake_call)
        chunk = SimpleNamespace(idx=1, name="c", spec="s", acceptance="a", module="router.py")
        stages.run_build(
            stages.StageSpec("build", "m", "codegen"), "goal", chunk, project,
            failure=failure,
        )
        return seen

    def test_a_format_failure_does_not_echo_the_bad_answer_back(self, monkeypatch, project):
        """2026-08-09: the builder was shown its own fenced answer under 'THE
        PREVIOUS ATTEMPT FAILED VALIDATION' and re-emitted it twice, byte-similar,
        until the chunk blocked. Quoting the shape we are trying to stop is how a
        retry becomes a re-roll."""
        bad = stages.NO_SECTIONS + "\n\n```python\n# router.py\ndef f(): pass\n```"
        seen = self._sent(monkeypatch, project, bad)
        assert "FAILED VALIDATION" not in seen["prompt"]
        assert "DISCARDED WITHOUT BEING READ" in seen["prompt"]
        assert "```python\n# router.py" not in seen["prompt"]
        assert "=== FILE: router.py ===" in seen["prompt"]

    def test_a_real_validation_failure_still_gets_the_output_and_diagnosis(
        self, monkeypatch, project
    ):
        seen = self._sent(monkeypatch, project, "E   assert 1 == 2")
        assert "FAILED VALIDATION" in seen["prompt"]
        assert "E   assert 1 == 2" in seen["prompt"]

    def test_build_overrides_the_codegen_role_system_prompt(self, monkeypatch, project):
        """`codegen`'s own system prompt says one module, no fences, no commentary
        -- which contradicts the two-file delimited answer BUILD_PROMPT asks for.
        The stage has to win that argument, every call."""
        seen = self._sent(monkeypatch, project, "")
        assert seen["system"] is stages.BUILD_SYSTEM
        assert "=== FILE:" in seen["system"]


# ---------------------------------------------------------------------------
# VRAM arithmetic — the thing that decides whether a swap happens
# ---------------------------------------------------------------------------

class TestRoster:
    def test_the_two_big_models_do_not_fit_together(self, shared_roster):
        assert not shared_roster.fits_together(
            "qwen/qwen2.5-coder-14b", "deepseek-r1-distill-qwen-14b"
        )

    def test_no_two_stage_models_fit_together_any_more(self, shared_roster):
        """2026-08-09: this used to be `test_the_resident_pair_does_fit`, asserting
        coder-7b(4465) + qwen3.5-9b(6246) = 10711 <= 11588. The builder moved to
        qwen/qwen2.5-coder-14b (8571) and every pair now blows the budget, so the
        assertion is inverted rather than deleted -- the arithmetic is still the
        thing that decides whether a swap happens, and it now says 'always'.

        Asserted on `shared_roster` (exclusivity off) ON PURPOSE: on the live roster
        the same assertion would pass even if every model shrank to 1 GiB, because
        the policy short-circuits it. This one has to fail if the MiB stop saying
        so -- that is the signal that exclusive residency has started costing
        something."""
        assert not shared_roster.fits_together("qwen/qwen2.5-coder-14b", "qwen/qwen3.5-9b")
        assert not shared_roster.fits_together("qwen/qwen2.5-coder-14b", "qwen3-vl-8b-instruct")

    def test_exclusive_residency_is_on_and_refuses_every_pair(self, roster):
        """One model at a time, whatever the arithmetic would have allowed."""
        assert roster.exclusive_residency
        # A pair that genuinely fits (4465 + 5898 = 10363 <= 11588) is still refused.
        assert not roster.fits_together("qwen2.5-coder-7b-instruct", "qwen3-vl-8b-instruct")
        # One model is still allowed to be resident, which is the entire point.
        assert roster.fits_together("qwen2.5-coder-7b-instruct")

    def test_every_distinct_handoff_costs_a_swap_under_exclusivity(self, roster):
        plan = roster.swap_plan()
        assert plan, "swap_plan produced nothing to check"
        for a, b, costs in plan:
            ma, mb = roster.stage(a).model, roster.stage(b).model
            assert costs == (ma != mb), f"{a}->{b} mis-reported its swap cost"

    def test_exclusivity_can_be_turned_off_from_the_environment(self, monkeypatch):
        """LLT_EXCLUSIVE=0 is the documented escape hatch; it must actually work,
        because the alternative when a small roster starts thrashing is editing
        roster.json mid-run."""
        path = Path(__file__).resolve().parent / "fixtures" / "roster.json"
        monkeypatch.setenv("LLT_EXCLUSIVE", "0")
        assert not Roster.load(path).exclusive_residency
        monkeypatch.setenv("LLT_EXCLUSIVE", "1")
        assert Roster.load(path).exclusive_residency

    def test_unknown_models_are_costed_pessimistically(self, roster):
        """An unknown model assumed free is how you end up silently on CPU."""
        assert roster.footprint_mib("something-new") >= max(roster.weights_mib.values())

    def test_single_model_roster_never_swaps(self, roster):
        """2026-10-11 (owner): every model-backed stage runs one model, so there
        is nothing to swap, even under exclusive residency. That model was
        google/gemma-4-12b-qat until 2026-11-08 and is recursivesi/flint now.
        Was `test_best_per_stage_really_does_swap`, then
        `test_all_gemma_roster_never_swaps`."""
        assert roster.policy == "best_per_stage"
        models = {roster.stage(s).model for s in ("plan", "research", "build", "review")}
        assert models == {"recursivesi/flint"}
        assert not any(costs for _, _, costs in roster.swap_plan())

    def test_resident_pair_policy_removes_all_swaps(self, shared_roster):
        """Flipped back 2026-10-11, as the old `..._now_swaps_too` docstring asked:
        resident_pair is all gemma now, so the no-swap property is restored."""
        pair = Roster({**shared_roster._data, "policy": "resident_pair"})
        assert not any(costs for _, _, costs in pair.swap_plan())

    def test_validate_has_no_model_under_either_policy(self, roster):
        for policy in ("best_per_stage", "resident_pair"):
            r = Roster({**roster._data, "policy": policy})
            assert r.stage("validate").is_deterministic


class TestModelControl:
    def test_ensure_unloads_what_will_not_fit(self, roster):
        calls: list[list[str]] = []

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                calls.append(args)
                import subprocess
                return subprocess.CompletedProcess(args, 0, "", "")

            def resident(self):
                return ["deepseek-r1-distill-qwen-14b"] if not calls else []

        ctl = FakeCtl(roster, lms_bin="lms")
        ev = ctl.ensure("qwen/qwen2.5-coder-14b")
        assert ["unload", "deepseek-r1-distill-qwen-14b"] in calls
        assert any(a[:2] == ["load", "qwen/qwen2.5-coder-14b"] for a in calls)
        assert ev.loaded

    def test_ensure_is_a_noop_when_already_alone_and_resident(self, roster):
        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                raise AssertionError(f"should not have run lms {args}")

            def resident(self):
                return ["qwen/qwen2.5-coder-14b"]

        ev = FakeCtl(roster, lms_bin="lms").ensure("qwen/qwen2.5-coder-14b")
        assert ev.skipped and not ev.loaded

    def test_a_model_that_still_fits_is_not_evicted_when_sharing_is_allowed(
        self, shared_roster
    ):
        """Evicting a resident model that fits beside the target gains nothing --
        the model after it cannot fit whatever we unload -- and the next chunk pays
        to load it back. Measured at 52s of a 134s run before this was fixed.

        2026-08-09: qwen3-vl + coder-7b (5898 + 4465 = 10363) WAS the real
        research -> build handoff, which is why it was the example. The builder is
        the 14b now, nothing shares the card, and exclusive residency is the default,
        so this covers the `exclusive_residency: false` path only. It stays because
        that path is what a small-model roster runs on, and the 52s regression it
        pins is still live there."""
        unloads: list[str] = []

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                import subprocess
                if args[0] == "unload":
                    unloads.append(args[1])
                return subprocess.CompletedProcess(args, 0, "", "")

            def resident(self):
                return ["qwen3-vl-8b-instruct"]

        ctl = FakeCtl(shared_roster, lms_bin="lms")
        ctl.ensure("qwen2.5-coder-7b-instruct", keep=("deepseek-r1-distill-qwen-14b",))
        assert unloads == [], f"evicted a model that fits: {unloads}"

    def test_exclusive_residency_evicts_even_a_model_that_fits(self, roster):
        """The new rule, and the inverse of the test above on the same pair: 10363
        MiB of 11588 is a fit, and it is evicted anyway. At 8.5 GB per stage model
        the only thing that clause could still keep is a stray from another process,
        and keeping one buys nothing while risking CPU offload on the next load."""
        unloads: list[str] = []

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                import subprocess
                if args[0] == "unload":
                    unloads.append(args[1])
                return subprocess.CompletedProcess(args, 0, "", "")

            def resident(self):
                return ["qwen3-vl-8b-instruct"] if not unloads else []

        ctl = FakeCtl(roster, lms_bin="lms")
        ev = ctl.ensure("qwen2.5-coder-7b-instruct", keep=("qwen3-vl-8b-instruct",))
        assert unloads == ["qwen3-vl-8b-instruct"], "kept a second model resident"
        assert ev.loaded and not ev.strays

    def test_keep_is_ignored_under_exclusive_residency(self, roster):
        """`keep` is the next stage's model. Honouring it here would be the one way
        to end a swap with two models up, so it must not survive the mode switch."""
        unloads: list[str] = []

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                import subprocess
                if args[0] == "unload":
                    unloads.append(args[1])
                return subprocess.CompletedProcess(args, 0, "", "")

            def resident(self):
                return ["deepseek-r1-distill-qwen-14b"] if not unloads else []

        ctl = FakeCtl(roster, lms_bin="lms")
        ctl.ensure("qwen3-vl-8b-instruct", keep=("deepseek-r1-distill-qwen-14b",))
        assert unloads == ["deepseek-r1-distill-qwen-14b"]

    def test_a_second_model_appearing_during_the_swap_is_reported(self, roster):
        """Another process on this box can JIT-load a model while we load ours. We
        cannot safely evict it mid-call, but silence would leave the run looking
        mysteriously slow, so `ensure` re-reads residency and says so."""
        seen: list[list[str]] = []

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                import subprocess
                seen.append(args)
                return subprocess.CompletedProcess(args, 0, "", "")

            def resident(self):
                # empty before the swap; someone else's model has appeared after it
                if not seen:
                    return []
                return ["qwen/qwen2.5-coder-14b", "google/gemma-4-12b-qat"]

        ev = FakeCtl(roster, lms_bin="lms").ensure("qwen/qwen2.5-coder-14b")
        assert ev.loaded
        assert ev.strays == ["google/gemma-4-12b-qat"]
        assert "WARNING" in ev.summary and "google/gemma-4-12b-qat" in ev.summary

    def test_a_target_resident_below_load_ctx_is_reloaded(self, roster):
        """2026-11-08: a resident model loaded SMALLER than LOAD_CTX (JIT, manual
        `lms load -c 8192`) used to be reused as-is, so the build got that window.
        It must be unloaded and loaded again at LOAD_CTX."""
        import json
        import subprocess
        from llt import modelctl
        calls: list[list[str]] = []
        state = {"ctx": 8192}

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                calls.append(args)
                if args[0] == "ps":
                    out = json.dumps([{"identifier": "recursivesi/flint",
                                       "contextLength": state["ctx"]}])
                    return subprocess.CompletedProcess(args, 0, out, "")
                if args[0] == "load":
                    state["ctx"] = int(args[args.index("-c") + 1])
                return subprocess.CompletedProcess(args, 0, "", "")

        ev = FakeCtl(roster, lms_bin="lms").ensure("recursivesi/flint")
        assert ["unload", "recursivesi/flint"] in calls
        assert ["load", "recursivesi/flint", "-c", str(modelctl.LOAD_CTX), "-y"] in calls
        assert ev.loaded and state["ctx"] == modelctl.LOAD_CTX

        calls.clear()
        ev2 = FakeCtl(roster, lms_bin="lms").ensure("recursivesi/flint")
        assert ev2.skipped and calls == [["ps", "--json"]]

    def test_the_skip_path_does_not_pay_for_a_verification_ps(self, roster):
        """Verification is only worth a subprocess after a real swap; the skip path
        has already established the invariant by reading residency."""
        reads = {"n": 0}

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                raise AssertionError(f"should not have run lms {args}")

            def resident(self):
                reads["n"] += 1
                return ["qwen/qwen2.5-coder-14b"]

        ev = FakeCtl(roster, lms_bin="lms").ensure("qwen/qwen2.5-coder-14b")
        assert ev.skipped and reads["n"] == 1

    def test_a_model_that_does_not_fit_is_evicted(self, roster):
        unloads: list[str] = []

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                import subprocess
                if args[0] == "unload":
                    unloads.append(args[1])
                return subprocess.CompletedProcess(args, 0, "", "")

            def resident(self):
                return ["qwen2.5-coder-7b-instruct", "qwen3-vl-8b-instruct"]

        ctl = FakeCtl(roster, lms_bin="lms")
        ctl.ensure("deepseek-r1-distill-qwen-14b")
        assert set(unloads) == {"qwen2.5-coder-7b-instruct", "qwen3-vl-8b-instruct"}

    def test_survivors_never_exceed_the_budget(self, shared_roster):
        """Three models that individually fit beside the target must not all be kept.
        (`exclusive_residency: false` path — with it on, none of them are kept.)"""
        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                import subprocess
                return subprocess.CompletedProcess(args, 0, "", "")

            def resident(self):
                return ["qwen3-vl-8b-instruct", "qwen/qwen3.5-9b", "google/gemma-4-12b-qat"]

        ctl = FakeCtl(shared_roster, lms_bin="lms")
        ev = ctl.ensure("qwen2.5-coder-7b-instruct")
        kept = [m for m in ctl.resident() if m not in ev.unloaded]
        total = shared_roster.footprint_mib("qwen2.5-coder-7b-instruct") + sum(
            shared_roster.footprint_mib(m) for m in kept
        )
        assert total <= shared_roster.budget_mib, f"{total} MiB over {shared_roster.budget_mib}"

    def test_exclusive_ensure_leaves_exactly_one_survivor(self, roster):
        """Same three residents, exclusive rule: all three go."""
        unloads: list[str] = []

        class FakeCtl(ModelControl):
            def _run(self, args, timeout=60):
                import subprocess
                if args[0] == "unload":
                    unloads.append(args[1])
                return subprocess.CompletedProcess(args, 0, "", "")

            def resident(self):
                pool = ["qwen3-vl-8b-instruct", "qwen/qwen3.5-9b", "google/gemma-4-12b-qat"]
                return [m for m in pool if m not in unloads]

        ctl = FakeCtl(roster, lms_bin="lms")
        ev = ctl.ensure("qwen/qwen2.5-coder-14b")
        assert set(ev.unloaded) == {
            "qwen3-vl-8b-instruct", "qwen/qwen3.5-9b", "google/gemma-4-12b-qat"
        }
        assert ev.loaded and ev.strays == []

    def test_disabled_lms_degrades_instead_of_touching_the_gpu(self, roster):
        """lms_bin="" must mean 'do not touch the GPU'. Before this was a distinct
        case from None, the constructor fell through to shutil.which() and this very
        test drove the real LM Studio."""
        ev = ModelControl(roster, lms_bin="").ensure("anything")
        assert ev.skipped and ev.error is None and not ev.loaded


# ---------------------------------------------------------------------------
# the loop's control flow
# ---------------------------------------------------------------------------

def _fake_result(stage: str, ok: bool, detail: str = "") -> stages.StageResult:
    return stages.StageResult(stage=stage, ok=ok, detail=detail, seconds=0.01, model="fake")


class TestEngine:
    def _engine(self, tmp_path, monkeypatch, roster):
        from llt import engine as engine_mod

        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        store = Store(tmp_path / "state.db")
        ctl = ModelControl(roster, lms_bin="")  # residency control off: never touch the GPU
        eng = engine_mod.Engine(roster=roster, store=store, modelctl=ctl)
        monkeypatch.setattr(eng, "_ensure_model", lambda *a, **k: _noop())
        from llt.sandbox import WORKSPACE  # noqa: F401
        monkeypatch.setattr("llt.sandbox.WORKSPACE", tmp_path / "workspace")
        return eng

    def test_a_chunk_blocks_after_max_attempts_instead_of_grinding(
        self, tmp_path, monkeypatch, roster
    ):
        eng = self._engine(tmp_path, monkeypatch, roster)
        monkeypatch.setattr(stages, "run_plan", lambda *a, **k: _fake_result("plan", True))
        builds = {"n": 0}

        def fake_build(*a, **k):
            builds["n"] += 1
            return _fake_result("build", True, "wrote x.py")

        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
        monkeypatch.setattr(stages, "run_build", fake_build)
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", False, "boom"))
        monkeypatch.setattr(stages, "run_review", lambda *a, **k: _fake_result("review", True, "fix it"))

        async def go():
            run_id = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id = run_id
            eng.status.goal = "g"
            eng.project = Project("demo", root=tmp_path / "workspace")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(run_id, [{"name": "c1", "module": "x.py", "spec": "s", "acceptance": "a"}])
            eng.status.chunk_total = 1
            await eng.start_loop()
            return run_id

        run_id = asyncio.run(go())
        chunks = eng.store.chunks(run_id)
        assert chunks[0].status == "blocked"
        assert builds["n"] == roster.max_build_attempts
        assert eng.store.progress(run_id)["blocked"] == 1

    def test_a_passing_chunk_seals_on_the_first_attempt(self, tmp_path, monkeypatch, roster):
        eng = self._engine(tmp_path, monkeypatch, roster)
        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
        monkeypatch.setattr(stages, "run_build", lambda *a, **k: _fake_result("build", True))
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", True, "2 test(s) passed"))
        monkeypatch.setattr(stages, "run_review", lambda *a, **k: _fake_result("review", True, "No blocking findings."))

        async def go():
            run_id = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id, eng.status.goal = run_id, "g"
            eng.project = Project("demo", root=tmp_path / "workspace")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(run_id, [
                {"name": "c1", "module": "x.py", "spec": "s", "acceptance": "a"},
                {"name": "c2", "module": "y.py", "spec": "s", "acceptance": "a"},
            ])
            eng.status.chunk_total = 2
            await eng.start_loop()
            return run_id

        run_id = asyncio.run(go())
        prog = eng.store.progress(run_id)
        assert prog["sealed"] == 2 and prog["blocked"] == 0
        assert all(c.attempts == 1 for c in eng.store.chunks(run_id))

    def test_review_is_skipped_on_a_pass_when_configured_off(self, tmp_path, monkeypatch, roster):
        """review_on_pass=false must drop only the audit, never the diagnosis."""
        lean = Roster({**roster._data, "review_on_pass": False})
        eng = self._engine(tmp_path, monkeypatch, lean)
        reviews = {"n": 0}

        def counting_review(*a, **k):
            reviews["n"] += 1
            return _fake_result("review", True, "finding")

        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
        monkeypatch.setattr(stages, "run_build", lambda *a, **k: _fake_result("build", True))
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", True, "1 test(s) passed"))
        monkeypatch.setattr(stages, "run_review", counting_review)

        async def go():
            run_id = eng.store.create_run("g", "demo", lean.policy)
            eng.status.run_id, eng.status.goal = run_id, "g"
            eng.project = Project("demo", root=tmp_path / "workspace")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(run_id, [{"name": "c1", "module": "x.py", "spec": "s", "acceptance": "a"}])
            await eng.start_loop()
            return run_id

        run_id = asyncio.run(go())
        assert reviews["n"] == 0, "a passing chunk must not pay for the audit"
        assert eng.store.progress(run_id)["sealed"] == 1

    def test_review_still_runs_on_failure_when_audit_is_off(self, tmp_path, monkeypatch, roster):
        lean = Roster({**roster._data, "review_on_pass": False})
        eng = self._engine(tmp_path, monkeypatch, lean)
        reviews = {"n": 0}

        def counting_review(*a, **k):
            reviews["n"] += 1
            return _fake_result("review", True, "root cause")

        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
        monkeypatch.setattr(stages, "run_build", lambda *a, **k: _fake_result("build", True))
        monkeypatch.setattr(stages, "run_validate", lambda *a, **k: _fake_result("validate", False, "boom"))
        monkeypatch.setattr(stages, "run_review", counting_review)

        async def go():
            run_id = eng.store.create_run("g", "demo", lean.policy)
            eng.status.run_id, eng.status.goal = run_id, "g"
            eng.project = Project("demo", root=tmp_path / "workspace")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(run_id, [{"name": "c1", "module": "x.py", "spec": "s", "acceptance": "a"}])
            await eng.start_loop()

        asyncio.run(go())
        assert reviews["n"] == lean.max_build_attempts, "diagnosis must survive the toggle"

    def test_review_sees_the_real_failure_text(self, tmp_path, monkeypatch, roster):
        """The reviewer must diagnose actual output, not predict a failure."""
        eng = self._engine(tmp_path, monkeypatch, roster)
        seen: list[str] = []

        monkeypatch.setattr(stages, "run_research", lambda *a, **k: _fake_result("research", True))
        monkeypatch.setattr(stages, "run_build", lambda *a, **k: _fake_result("build", True))
        monkeypatch.setattr(
            stages, "run_validate",
            lambda *a, **k: _fake_result("validate", False, "E   assert 5 == 6"),
        )

        def fake_review(spec, chunk, project, validation, log_dir=None, contract=None):
            seen.append(validation.detail)
            return _fake_result("review", True, "off by one")

        monkeypatch.setattr(stages, "run_review", fake_review)

        async def go():
            run_id = eng.store.create_run("g", "demo", roster.policy)
            eng.status.run_id, eng.status.goal = run_id, "g"
            eng.project = Project("demo", root=tmp_path / "workspace")
            eng.log_dir = tmp_path / "logs"
            eng.store.add_chunks(run_id, [{"name": "c1", "module": "x.py", "spec": "s", "acceptance": "a"}])
            await eng.start_loop()

        asyncio.run(go())
        assert seen and all("assert 5 == 6" in s for s in seen)


async def _noop() -> float:
    return 0.0


# ---------------------------------------------------------------------------
# state
# ---------------------------------------------------------------------------

class TestStore:
    def test_next_chunk_never_skips_ahead(self, tmp_path):
        s = Store(tmp_path / "s.db")
        rid = s.create_run("g", "p", "best_per_stage")
        s.add_chunks(rid, [{"name": f"c{i}", "module": f"m{i}.py", "spec": "s"} for i in range(1, 4)])
        assert s.next_chunk(rid).idx == 1
        s.seal_chunk(s.next_chunk(rid).id)
        assert s.next_chunk(rid).idx == 2
        s.update_chunk(s.next_chunk(rid).id, status="blocked")
        assert s.next_chunk(rid).idx == 3

    def test_update_chunk_rejects_unknown_columns(self, tmp_path):
        """Column names are interpolated into the SQL, so the allow-list is what
        keeps that safe. Values go through placeholders and need no guard."""
        s = Store(tmp_path / "s.db")
        rid = s.create_run("g", "p", "x")
        c = s.add_chunks(rid, [{"name": "c", "module": "m.py", "spec": "s"}])[0]
        with pytest.raises(ValueError):
            s.update_chunk(c.id, nonsense="x")
        with pytest.raises(ValueError):
            s.update_chunk(c.id, **{"status=1, name": "x"})
        s.update_chunk(c.id, status="sealed'; DROP TABLE chunks--")
        assert s.chunks(rid)[0].status == "sealed'; DROP TABLE chunks--"

    def test_progress_counts_and_timing(self, tmp_path):
        s = Store(tmp_path / "s.db")
        rid = s.create_run("g", "p", "x")
        cs = s.add_chunks(rid, [{"name": "a", "module": "a.py", "spec": ""},
                                {"name": "b", "module": "b.py", "spec": ""}])
        s.seal_chunk(cs[0].id)
        s.log(rid, "build", "ok", seconds=10.0, swap_s=30.0)
        p = s.progress(rid)
        assert p == {"total": 2, "sealed": 1, "blocked": 0, "pending": 1,
                     "model_seconds": 10.0, "swap_seconds": 30.0}


def test_roster_json_is_valid():
    data = json.loads((Path(__file__).resolve().parent / "fixtures" / "roster.json").read_text(encoding="utf-8"))
    assert data["stages"]["validate"]["model"] is None, "validate must never name a model"


# ---------------------------------------------------------------------------
# the interface itself
# ---------------------------------------------------------------------------

class TestTUI:
    """Drives the real Textual app headlessly. Catches the whole class of breakage
    -- bad CSS, a widget id that does not exist, a command that raises -- that unit
    tests on the engine cannot see and that otherwise only shows up on launch."""

    def _app(self, tmp_path, monkeypatch, roster):
        import llt.state as state_mod
        import llt.sandbox as sandbox_mod
        import llt.engine as engine_mod
        from llt.tui import LoopApp

        monkeypatch.setattr(state_mod, "STATE_DB", tmp_path / "t.db")
        monkeypatch.setattr(sandbox_mod, "WORKSPACE", tmp_path / "ws")
        monkeypatch.setattr(engine_mod, "RUN_LOG_DIR", tmp_path / "logs")
        app = LoopApp(roster=roster)
        app.engine.modelctl = ModelControl(roster, lms_bin="")  # never touch the GPU
        return app

    @pytest.mark.asyncio
    async def test_app_starts_and_renders(self, tmp_path, monkeypatch, roster):
        app = self._app(tmp_path, monkeypatch, roster)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.query_one("#log") is not None
            assert app.query_one("#sidebar") is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cmd",
        ["help", "status", "chunks", "files", "roster", "vram", "runs", "why 1", "reset",
         "contract", "contract strict", "contract defi_live", "contract nosuchprofile",
         "nonsense"],
    )
    async def test_every_command_survives_with_no_run(self, tmp_path, monkeypatch, roster, cmd):
        """Each of these is reachable before a goal is ever set. None may raise."""
        app = self._app(tmp_path, monkeypatch, roster)
        async with app.run_test() as pilot:
            await app._dispatch(cmd)
            await pilot.pause()

    @pytest.mark.asyncio
    async def test_run_without_a_goal_is_refused_not_crashed(self, tmp_path, monkeypatch, roster):
        app = self._app(tmp_path, monkeypatch, roster)
        async with app.run_test() as pilot:
            await app._dispatch("run")
            await pilot.pause()
            assert app.engine.status.run_id is None

    @pytest.mark.asyncio
    async def test_no_binding_collides_with_a_reserved_key(self, tmp_path, monkeypatch, roster):
        """ctrl+p is Textual's command palette. Declaring it silently lost the
        binding -- the footer read "^p palette" and pause never fired. Only a
        screenshot revealed it, so this asserts it instead."""
        RESERVED = {"ctrl+p", "ctrl+q"}
        app = self._app(tmp_path, monkeypatch, roster)
        declared = {
            (b.key if hasattr(b, "key") else b[0]).lower()
            for b in app.BINDINGS
        }
        assert not (declared & RESERVED), f"binding shadowed by Textual: {declared & RESERVED}"

    @pytest.mark.asyncio
    async def test_pause_binding_actually_reaches_the_engine(self, tmp_path, monkeypatch, roster):
        app = self._app(tmp_path, monkeypatch, roster)
        async with app.run_test() as pilot:
            app.engine.status.state = "running"
            await pilot.press("f2")
            await pilot.pause()
            assert app.engine.status.state == "paused"
            await pilot.press("f2")
            await pilot.pause()
            assert app.engine.status.state == "running"

    @pytest.mark.asyncio
    async def test_sidebar_lines_never_exceed_the_panel_width(self, tmp_path, monkeypatch, roster):
        """A value wider than the panel soft-wraps mid-word and reads as a broken
        layout. Long goals and long model ids are the normal case, not the edge."""
        from llt.tui import SIDEBAR_W
        from rich.text import Text

        app = self._app(tmp_path, monkeypatch, roster)
        async with app.run_test() as pilot:
            e = app.engine
            e.status.goal = "a very long goal " * 8
            e.status.project = "a-very-long-project-slug-" * 4
            e.status.state, e.status.stage = "running", "build"
            e.status.chunk_name = "an unusually long chunk name that keeps going"
            e.status.model = "deepseek-r1-distill-qwen-14b-with-a-long-suffix"
            e.status.chunk_idx, e.status.chunk_total = 3, 4
            app._refresh_sidebar()
            await pilot.pause()

            plain = Text.from_markup(app._sidebar_text()).plain
            for line in plain.splitlines():
                assert len(line) <= SIDEBAR_W - 4, f"{len(line)} cols: {line!r}"

    @pytest.mark.asyncio
    async def test_model_output_cannot_forge_markup_in_the_log(self, tmp_path, monkeypatch, roster):
        """Stage detail is model-written text rendered into a markup-enabled log.
        Unescaped, a '[/]' in a traceback would corrupt the display or raise."""
        app = self._app(tmp_path, monkeypatch, roster)
        async with app.run_test() as pilot:
            app._on_event({
                "kind": "stage_end", "stage": "validate", "ok": False, "seconds": 0.1,
                "detail": "E   assert x == [bold red]evil[/] and item[0] [/not-a-tag]",
            })
            await pilot.pause()


# ---------------------------------------------------------------------------
# a blocked chunk must not take the rest of the run down with it
# ---------------------------------------------------------------------------

class TestQuarantine:
    """Run 1, chunk 2: chunk 1 blocked leaving a module that raised NameError at
    import. pytest aborts the whole session on a collection error, so chunk 2 failed
    for a reason that had nothing to do with what it wrote -- and would have failed
    whatever it wrote. One bad chunk killed the run."""

    BROKEN = "raise NameError('DecimalContext')\n"
    BROKEN_TEST = "from broken import x\n\ndef test_x():\n    assert x\n"
    GOOD = "def add(a, b):\n    return a + b\n"
    GOOD_TEST = (
        "from good import add\n\n"
        "def test_add():\n    assert add(1, 1) == 2\n    assert add(0, 0) == 0\n"
    )

    def _poison(self, project):
        project.write("broken.py", self.BROKEN)
        project.write("tests/test_broken.py", self.BROKEN_TEST)
        project.write("good.py", self.GOOD)
        project.write("tests/test_good.py", self.GOOD_TEST)

    def test_a_broken_module_blocks_collection_for_everyone(self, project):
        self._poison(project)
        assert not stages.run_validate(project).ok, "precondition: the run is poisoned"

    def test_quarantine_frees_the_later_chunk(self, project):
        self._poison(project)
        moved = project.quarantine(project.chunk_files("broken.py"))
        assert set(moved) == {"broken.py", "tests/test_broken.py"}
        r = stages.run_validate(project)
        assert r.ok, r.detail

    def test_quarantined_files_are_kept_not_deleted(self, project):
        project.write("broken.py", "raise NameError('x')\n")
        project.quarantine(["broken.py"])
        assert (project.root / "_blocked" / "broken.py").exists()
        assert not (project.root / "broken.py").exists()

    def test_quarantined_files_leave_the_snapshot(self, project):
        project.write("broken.py", "SENTINEL = 1\n")
        assert "SENTINEL" in project.snapshot()
        project.quarantine(["broken.py"])
        assert "SENTINEL" not in project.snapshot()

    def test_chunk_files_matches_what_build_writes(self, project):
        """If build's naming and quarantine's guess ever diverge, quarantine silently
        moves nothing and the cascade bug comes straight back."""
        assert project.chunk_files("fees.py") == ["fees.py", "tests/test_fees.py"]


# ---------------------------------------------------------------------------
# launching with the wrong interpreter
# ---------------------------------------------------------------------------

def _load_launcher():
    """The launcher now lives in the package as ``llt.cli``."""
    import importlib
    return importlib.import_module("llt.cli")


class TestInterpreterDiagnostic:
    """A bare ModuleNotFoundError is a bad failure here. On Windows `python` is
    rarely the Python you think it is: textual was installed into the repo venv
    while a fresh PowerShell resolved `python` to an unrelated venv earlier on
    PATH. The traceback named neither interpreter."""

    def test_it_names_the_running_interpreter_and_the_fix(self, capsys):
        mod = _load_launcher()
        rc = mod._explain_missing_ui_dep(ImportError(name="textual"))
        err = capsys.readouterr().err

        assert rc == 2, "must be a clean non-zero exit, not a traceback"
        assert "textual" in err
        assert sys.executable in err, "must say which Python was looking"
        assert "--headless" in err, "must offer the path that needs no UI package"

    def test_it_points_at_an_interpreter_that_actually_has_the_module(self, capsys):
        mod = _load_launcher()
        found = mod.find_interpreter_with("textual")
        mod._explain_missing_ui_dep(ImportError(name="textual"))
        err = capsys.readouterr().err
        if found is not None:
            assert str(found) in err
        else:
            assert "pip install" in err, "with no candidate, it must say how to install"

    def test_it_never_suggests_the_interpreter_that_just_failed(self):
        """Pointing at the Python that cannot run it would be worse than useless."""
        mod = _load_launcher()
        found = mod.find_interpreter_with("textual")
        if found is not None:
            assert found.resolve() != pathlib.Path(sys.executable).resolve()

    def test_unknown_module_name_falls_back_to_textual(self, capsys):
        mod = _load_launcher()
        mod._explain_missing_ui_dep(ImportError("something odd"))
        assert "textual" in capsys.readouterr().err


def test_powershell_launcher_exists_and_prefers_the_repo_venv():
    """The old path-based launchers are gone; the `millterminal` command from the
    installed package replaces them, so none of them may linger in the repo."""
    root = pathlib.Path(__file__).resolve().parents[1]
    for old in ("llt.ps1", "localmill.ps1", "llt.py", "localmill.py"):
        assert not (root / old).exists(), old
    body = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'millterminal = "llt.cli:main"' in body
    assert 'name = "millterminal"' in body
