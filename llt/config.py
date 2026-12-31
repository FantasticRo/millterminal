#!/usr/bin/env python3
"""Paths and roster configuration for LocalMill.

Everything tunable lives in ``roster.json`` next to the package, so switching the
model policy never means editing code. This module only loads it and answers
"which model runs stage X".
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .user_paths import resolve_paths

# Used to harvest verified addresses out of the reference-facts text.
_EVM_IN_TEXT = re.compile(r"0x[0-9a-fA-F]{40}")


def _hash_sources(where: "Path | None" = None) -> str:
    """Fingerprint of the package's source files."""
    import hashlib
    h = hashlib.sha256()
    for p in sorted(Path(where or Path(__file__).resolve().parent).glob("*.py")):
        h.update(p.name.encode("utf-8"))
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"<unreadable>")
    return h.hexdigest()[:12]


# Captured AT IMPORT, so it describes the code this process actually loaded.
# Recomputing it later reads whatever is on disk now -- and the gap between the two
# is the thing run 4 could not see.
SOURCE_FINGERPRINT = _hash_sources()


def stale_sources() -> tuple[str, str, bool]:
    """(loaded, on_disk, is_stale) for the running process.

    WHY THIS EXISTS
        Run 4 took 23 minutes and produced nothing useful because it executed
        pre-change code: a long-lived process had bound its imports before the files
        were edited, and Python never re-reads them. Every symptom pointed at the
        models. The only proof was diffing a stored prompt against the source.

        Editing this package while a TUI is open is the normal way to hit it, so the
        loop should say so rather than leaving it to forensics.
    """
    on_disk = _hash_sources()
    return SOURCE_FINGERPRINT, on_disk, SOURCE_FINGERPRINT != on_disk

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_ROSTER_PATH = HERE / "default_roster.json"
_USER_PATHS = resolve_paths(sys.platform, dict(os.environ), str(Path.home()))
ROSTER_PATH = Path(_USER_PATHS["roster"])
WORKSPACE = Path(_USER_PATHS["workspace"])
STATE_DB = Path(_USER_PATHS["db"])
RUN_LOG_DIR = Path(_USER_PATHS["logs"])

# The delegation helper we shell out to. Reused rather than reimplemented so every
# call lands in the existing telemetry DB with its savings row, honours the
# inflight markers the idle-unload reaper reads, and obeys the timeout policy.
LOCAL_LLM = Path(
    os.environ.get("LOCAL_LLM_PATH", Path.home() / ".claude" / "tools" / "local_llm.py")
)

# The ordered loop. `validate` sits between build and review on purpose: review
# reads a real failure, it does not predict one.
STAGES = ("research", "build", "validate", "review")


@dataclass(frozen=True)
class Contract:
    """What generated code is ALLOWED to do -- and what the gate will enforce.

    WHY THIS EXISTS
        Run 3 sealed nothing, but it came within one missing dev dependency of
        sealing ``client.py``, which did ``import requests`` and POSTed to a live
        RPC endpoint. Both are forbidden by BUILD_PROMPT's HARD RULES. Neither was
        checked anywhere: "standard library only" existed solely as prompt text.

        A rule the gate does not check is a suggestion. So every rule the prompt
        states now lives here, with a gate behind it, and the prompt is *generated*
        from these values rather than restating them by hand -- which is what keeps
        the two from drifting apart again.

    It is also the "project mode" switch. A DeFi swap builder genuinely needs
    ``web3`` and ``eth_account`` and a real RPC; that is not a harder goal, it is a
    different contract. Set ``allow_imports`` and ``allow_network`` in roster.json
    and both the prompt and the gate move together.
    """

    name: str = "strict"
    allow_imports: frozenset[str] = frozenset()
    allow_network: bool = False
    # Hostnames the tests may reach when allow_network is on. EMPTY MEANS ANYWHERE,
    # which is almost never what you want: "can reach BSC" and "can reach the whole
    # internet" are very different jails for code a 7B model wrote.
    network_allowlist: tuple[str, ...] = ()
    min_assertions: int = 2
    # Addresses verified by a human. Membership only *suppresses* a fabrication
    # finding; it never causes one.
    known_addresses: frozenset[str] = frozenset()
    # Strict mode: every literal address must be in known_addresses. Off by default
    # because it blocks legitimately derived addresses; worth turning on for a run
    # whose whole output is chain constants.
    require_known_addresses: bool = False
    # Verified domain constants handed to the model. Without this a model needing
    # the PancakeSwap router address has three options -- know it, invent it (the
    # fabrication gate refuses that), or raise NotImplementedError. There was no
    # channel for "here are the facts", so correct work was unreachable.
    reference_facts: tuple[str, ...] = ()
    # Things this project deliberately does not do. Named so the planner treats them
    # as out of scope rather than as proof the goal is impossible: run 9 refused a
    # swap goal because it assumed signing was required, when unsigned calldata was
    # both buildable and the actual intent.
    out_of_scope: tuple[str, ...] = ()
    # AST mutation micro-gate for self-written tests.
    mutation_check: bool = False
    mutation_max_count: int = 3

    @classmethod
    def from_dict(cls, data: dict | None, name: str = "strict") -> "Contract":
        data = data or {}
        facts = tuple(str(f) for f in data.get("reference_facts", []) if str(f).strip())
        known = {
            str(a).strip().lower() for a in data.get("known_addresses", []) if str(a).strip()
        }
        # Addresses stated in the facts are, by definition, the verified ones. Pulling
        # them out here keeps a single source of truth: adding a fact to the prompt
        # cannot leave the gate refusing the address it just handed over.
        for fact in facts:
            known.update(m.group(0).lower() for m in _EVM_IN_TEXT.finditer(fact))
        return cls(
            name=name,
            allow_imports=frozenset(str(x).strip() for x in data.get("allow_imports", []) if str(x).strip()),
            allow_network=bool(data.get("allow_network", False)),
            network_allowlist=tuple(
                str(h).strip().lower() for h in data.get("network_allowlist", []) if str(h).strip()
            ),
            min_assertions=int(data.get("min_assertions", 2)),
            known_addresses=frozenset(known),
            require_known_addresses=bool(data.get("require_known_addresses", False)),
            reference_facts=facts,
            out_of_scope=tuple(
                str(s) for s in data.get("out_of_scope", []) if str(s).strip()
            ),
            mutation_check=bool(data.get("mutation_check", False)),
            mutation_max_count=int(data.get("mutation_max_count", 3)),
        )

    def feasibility_text(self, profile_name: str = "python") -> str:
        """The 'is this goal possible' criteria, DERIVED from what is allowed.

        This paragraph used to be hardcoded in strict-flavoured language -- "a goal
        needing a live network service, a third-party package, or cryptography the
        standard library does not contain cannot be built here" -- and it was sent
        verbatim under `defi_live`, which permits all three. Run 9 got that prompt,
        found it contradicted the rules listed six lines above, and refused a goal it
        was fully equipped to plan.

        Deriving it here is the whole point of this class. A criterion that does not
        move with the contract is a criterion that will eventually contradict it.
        """
        if profile_name in ("csharp", "web"):
            runtime = "the .NET SDK" if profile_name == "csharp" else "Node/browser built-ins"
            unavailable = "NuGet installs" if profile_name == "csharp" else "npm or CDN packages"
            raise_style = (
                '`throw new NotImplementedException("reason")`'
                if profile_name == "csharp"
                else '`throw new Error("reason")`'
            )
            lines = [
                f"The builder has {runtime} and nothing else -- no {unavailable}, no network."
            ]
            if self.allow_imports or self.allow_network:
                lines = ["This goal is NOT automatically impossible. "]
                allowed = []
                if self.allow_imports:
                    allowed.append(f"use {', '.join(sorted(self.allow_imports))}")
                if self.allow_network:
                    where = ", ".join(self.network_allowlist) if self.network_allowlist else "any host"
                    allowed.append(f"make real network calls to {where}")
                lines[0] += "You CAN: " + "; ".join(allowed) + "."
            if self.out_of_scope:
                lines.append(
                    "Out of scope for this project -- do NOT plan a chunk for these, and "
                    "do not treat their absence as making the goal impossible: "
                    + "; ".join(self.out_of_scope) + "."
                )
            lines.append(
                "PREFER PLANNING OVER REFUSING. If only PART of the goal is buildable, "
                "plan that part and silently leave the rest out -- a partial plan of "
                "verifiable chunks is a good answer. Declare the goal infeasible ONLY if "
                "NOTHING useful can be built under the rules above. If you do, reply with "
                "ONLY this and nothing else:"
            )
            return "\n".join(lines) + f"\nIf a required operation is unavailable, {raise_style}."

        can = []
        if self.allow_imports:
            can.append(f"import {', '.join(sorted(self.allow_imports))}")
        if self.allow_network:
            where = ", ".join(self.network_allowlist) if self.network_allowlist else "any host"
            can.append(f"make real network calls to {where}")
        if self.reference_facts:
            can.append("use the verified constants listed below")

        lines = []
        if can:
            lines.append(
                "This goal is NOT automatically impossible. You CAN: "
                + "; ".join(can) + "."
            )
        else:
            lines.append(
                "The builder has the Python standard library and nothing else -- no "
                "third-party package, no network, and no cryptography the stdlib "
                "lacks (secp256k1 signing, and keccak-256: hashlib provides NIST "
                "SHA3, which is NOT keccak)."
            )
        if self.out_of_scope:
            lines.append(
                "Out of scope for this project -- do NOT plan a chunk for these, and "
                "do not treat their absence as making the goal impossible: "
                + "; ".join(self.out_of_scope) + "."
            )
        lines.append(
            "PREFER PLANNING OVER REFUSING. If only PART of the goal is buildable, "
            "plan that part and silently leave the rest out -- a partial plan of "
            "verifiable chunks is a good answer. Declare the goal infeasible ONLY if "
            "NOTHING useful can be built under the rules above. If you do, reply with "
            "ONLY this and nothing else:"
        )
        return "\n".join(lines)

    def facts_text(self) -> str:
        """The verified-constants block injected into research and build prompts."""
        if not self.reference_facts:
            return ""
        lines = "\n".join(f"- {f}" for f in self.reference_facts)
        return (
            "VERIFIED CONSTANTS AND FACTS (use these EXACTLY; they are the only\n"
            "chain constants you may treat as known. Anything not listed here you do\n"
            "NOT know -- raise NotImplementedError rather than writing a plausible value.)\n"
            f"{lines}\n"
        )

    def rules_text(self, local_modules: Iterable[str] = (),
                   profile_name: str = "python") -> str:
        """The HARD RULES block, rendered from the values the gate actually enforces.

        Both BUILD_PROMPT and the review prompt embed this. The reviewer being kept
        ignorant of these rules is why 6 of run 3's 12 reviews prescribed a fix the
        builder was forbidden to apply ("pip install pytest-mock" x3, "implement
        proper ECDSA signing" x3).

        `local_modules` names the top-level packages that already exist in the
        project being built. `_import_scan` has ALWAYS allowed these -- it does
        `allowed |= _local_module_names(project)` -- but nothing in the prompt
        said so, and "there is no install step and nothing else is available"
        reads as a denial of them.

        project-h/t06 lost four attempts to exactly that. The card told the
        builder to import `Panel, Series, SourceResult` from `telemetry.contract`;
        gemma wrote `I cannot actually import from non-existent modules` into the
        module as a comment and re-declared lookalike dataclasses, which the judge
        rejected as a blocker every single attempt. The gate would have passed the
        real import. Only the prompt refused it.

        A rule the gate does not enforce is a suggestion -- and a permission the
        prompt denies is a wall, which is the same drift in the other direction.
        """
        if profile_name in ("csharp", "web"):
            if profile_name == "csharp":
                base = ".NET SDK only. No NuGet installs and no third-party packages."
                unavailable = 'throw new NotImplementedException("reason")'
            else:
                base = "Node/browser built-ins only. No npm packages or CDN dependencies."
                unavailable = 'throw new Error("reason")'
            if self.allow_imports:
                base += " Approved packages: " + ", ".join(sorted(self.allow_imports)) + "."
            names = sorted({str(m).strip() for m in local_modules if str(m).strip()})
            lines = [f"- {base}"]
            if names:
                lines.append(
                    "- The import rule above is about external packages. The project's own "
                    "modules are available: " + ", ".join(names) + "."
                )
            if not self.allow_network:
                lines.append("- NO network access. Do not call live endpoints or services.")
            elif self.network_allowlist:
                lines.append("- Network access is permitted ONLY to: " +
                             ", ".join(self.network_allowlist) + ".")
            else:
                lines.append("- Network access is permitted, to any host.")
            lines.extend([
                f"- Fully implement everything. If something genuinely cannot be done, `{unavailable}`."
                " NEVER return a placeholder value or a plausible replacement.",
                "- No comment may describe the code as a placeholder, simplified, a dummy,"
                " a stub, or something to fix later. If it deserves that comment, throw instead.",
                "- Never invent a contract address or other chain constant. If unknown, throw "
                "rather than writing a plausible one.",
                f"- Tests must contain at least {self.min_assertions} real assertions covering"
                " the acceptance criterion, including one edge case.",
                "- No interactive input, and no writing files outside the test's temporary area.",
            ])
            return "\n".join(lines)

        if self.allow_imports:
            extra = ", ".join(sorted(self.allow_imports))
            imports = f"Standard library only, plus pytest and these approved packages: {extra}."
        else:
            imports = (
                "Standard library ONLY. No third-party imports at all except pytest "
                "in the test file -- not requests, not web3, not eth_account, not "
                "pytest-mock. There is no install step and no third-party package "
                "is available."
            )
        names = sorted({str(m).strip() for m in local_modules if str(m).strip()})
        first_party = ""
        if names:
            first_party = (
                "The import rule above is about THIRD-PARTY packages. The project's "
                "own modules are NOT third-party. These already exist in this "
                "repository and are importable: " + ", ".join(names) + ". "
                "When the spec names "
                "one, import it by the exact dotted path the spec gives and use what "
                "it provides. Do NOT re-declare a class, dataclass or function that "
                "one of them already defines, and do not treat it as missing -- a "
                "local lookalike of a real project type is a placeholder with extra "
                "steps, and it will be rejected as one."
            )
        if not self.allow_network:
            net = (
                "NO network access. Sockets are blocked when the tests run, so any "
                "code that needs a live endpoint cannot be verified and must not be written."
            )
        elif self.network_allowlist:
            hosts = ", ".join(self.network_allowlist)
            net = (
                f"Network access is permitted ONLY to: {hosts}. Every other host is "
                f"blocked at the socket, so do not call any other service. Tests that "
                f"hit the network must assert INVARIANTS (a positive integer, a 42-char "
                f"address, a known decimals value) and never a live price, balance or "
                f"block number, which change between runs and would make the test lie."
            )
        else:
            net = "Network access is permitted, to any host."
        return "\n".join([
            f"- {imports}",
            *([f"- {first_party}"] if first_party else []),
            f"- {net}",
            "- Fully implement everything. If something genuinely cannot be done with"
            " what is available, `raise NotImplementedError(\"reason\")`. NEVER return"
            " a placeholder value such as None, {}, or {\"status\": \"success\"}, and"
            " never return a value derived from a secret to stand in for a real"
            " computation -- that is the one failure this project rejects outright.",
            "- No comment may describe the code as a placeholder, simplified, a dummy,"
            " a stub, or something to fix later. If it deserves that comment, raise instead.",
            "- Never invent a contract address or other chain constant. If you do not"
            " know it, raise NotImplementedError rather than writing a plausible one.",
            f"- The test file must import the module by name (no sys.path hacks) and"
            f" contain at least {self.min_assertions} real assertions covering the"
            f" acceptance criterion, including one edge case.",
            "- No `input()`, and no writing files outside the test's tmp_path.",
        ])


@dataclass(frozen=True)
class StageSpec:
    """How one stage of the loop is executed."""

    name: str
    model: str | None
    role: str | None
    temperature: float | None = None
    max_tokens: int | None = None
    timeout_s: int | None = None
    why: str = ""
    #: Tokens the model may think before a build answer. None or 0 skips thinking.
    think_tokens: int | None = None

    @property
    def is_deterministic(self) -> bool:
        """True when this stage consults no model at all (i.e. `validate`)."""
        return self.model is None


class Roster:
    """The stage -> model map, plus the VRAM arithmetic that governs swapping."""

    def __init__(self, data: dict):
        self._data = data
        self.policy: str = data.get("policy", "best_per_stage")
        raw = (
            data["stages"]
            if self.policy != "resident_pair"
            else {**data["stages"], **data.get("resident_pair", {})}
        )
        self.stages: dict[str, StageSpec] = {
            name: StageSpec(
                name=name,
                model=spec.get("model"),
                role=spec.get("role"),
                temperature=spec.get("temperature"),
                max_tokens=spec.get("max_tokens"),
                timeout_s=spec.get("timeout_s"),
                why=spec.get("why", ""),
                think_tokens=spec.get("think_tokens"),
            )
            for name, spec in raw.items()
        }
        vram = data.get("vram", {})
        self.total_mib: int = vram.get("total_mib", 12288)
        self.reserved_mib: int = vram.get("reserved_mib", 700)
        self.kv_overhead_mib: int = vram.get("kv_overhead_mib", 900)
        self.weights_mib: dict[str, int] = vram.get("weights_mib", {})
        # EXCLUSIVE RESIDENCY (2026-08-09, with the 14b builder). One model on the
        # card at a time, full stop -- the loop never has two loaded at once.
        #
        # Why this became a rule rather than an outcome of the arithmetic: at these
        # sizes no two stage models fit anyway (8571 + 5898 against an 11588 MiB
        # budget), so "keep whatever fits" can now only ever keep something that is
        # NOT a stage model -- a stray left resident by another tool on this box
        # (local_llm.py, a planq worker, the email organizer). Those are costed from
        # `weights_mib` if we know them and pessimistically if we do not, and either
        # way keeping one buys nothing and risks pushing the next 8.5 GB load into
        # CPU offload, which does not error -- it just makes a 30s stage take
        # minutes. Enforced in modelctl.ensure(); see its docstring.
        #
        # Set vram.exclusive_residency false (or LLT_EXCLUSIVE=0) for the old
        # fits-together behaviour. Only worth it on a roster whose models genuinely
        # share a card -- e.g. coder-7b(4465) + qwen3.5-9b(6246).
        self.exclusive_residency: bool = bool(vram.get("exclusive_residency", True))
        env_exclusive = os.environ.get("LLT_EXCLUSIVE", "").strip()
        if env_exclusive:
            self.exclusive_residency = env_exclusive not in ("0", "false", "False", "no")
        self.max_build_attempts: int = data.get("max_build_attempts", 3)
        # Contract profiles, selected the same way `policy` selects a roster. The
        # default stays strict on purpose: a permissive contract is the right tool
        # for a DeFi integration goal and the wrong default for everything else.
        # Override per run with LLT_CONTRACT=<name> or --contract <name>.
        profiles: dict = data.get("contracts") or {}
        wanted = os.environ.get("LLT_CONTRACT") or data.get("contract_profile") or "strict"
        if profiles:
            if wanted not in profiles:
                raise KeyError(
                    f"unknown contract profile {wanted!r}; known: {sorted(profiles)}"
                )
            self.contract = Contract.from_dict(profiles[wanted], name=wanted)
        else:  # older roster with a single inline contract
            self.contract = Contract.from_dict(data.get("contract"), name="contract")
        self.contract_profiles: list[str] = sorted(profiles)
        # The off switch for the feasibility gate. It exists because a planner that
        # can refuse WILL sometimes refuse wrongly, and when it does there must be a
        # way past it that is not "edit the prompt". Set false (or pass
        # --force / LLT_FORCE=1) and an "infeasible" verdict is ignored: the planner
        # is told to decompose regardless and the loop finds out by building.
        self.allow_infeasible_verdict: bool = bool(
            data.get("allow_infeasible_verdict", True)
        )
        if os.environ.get("LLT_FORCE", "").strip() not in ("", "0", "false", "False"):
            self.allow_infeasible_verdict = False
        # Run 3 blocked all four chunks for the same structural reason and spent ~15
        # minutes proving it twice more after the pattern was established. Stop the
        # run once this many chunks block back to back; 0 disables.
        self.max_consecutive_blocks: int = int(data.get("max_consecutive_blocks", 2))
        # A rebuild that returns byte-identical files has not responded to the
        # diagnosis, and reviewing it again cannot produce a different one.
        self.block_on_identical_rebuild: bool = bool(
            data.get("block_on_identical_rebuild", True)
        )
        # Block a chunk once this many builds IN A ROW fail the exact same set of
        # tests; 0 disables. Off for native runs; the kanban adapter turns it on
        # (project-d/t09: 15 of 19 builds re-failed one test).
        self.stuck_after_builds: int = int(data.get("stuck_after_builds", 0))
        # Skip the reasoning model when pytest has already named the fault in one
        # line (NameError, ImportError, a missing fixture, or one of our own
        # deterministic gate verdicts).
        self.review_self_explanatory: bool = bool(
            data.get("review_self_explanatory", False)
        )
        # Review after a *failed* validation is what makes a retry smarter than a
        # re-roll, so it is not optional. Review after a *passed* one is an audit,
        # and on measured runs it is 95% of the wall time. This toggles only the
        # second. See _review_on_pass_comment in roster.json.
        #
        # Default flipped to False after run 4, where the post-pass audit produced
        # nothing of value and then timed out, ending the run. It buys commentary on
        # code the gate has already accepted; that is a thing to opt into.
        self.review_on_pass: bool = bool(data.get("review_on_pass", False))

    # -- loading -----------------------------------------------------------

    @classmethod
    def load(cls, path: Path | None = None) -> "Roster":
        """Load a roster.

        An explicit ``path`` always wins and is never modified. With no path the
        user roster is read if it exists, otherwise the packaged default, whose
        non-deterministic stage models ``LLT_MODEL`` may replace.
        """
        if path:
            return cls(json.loads(Path(path).read_text(encoding="utf-8")))
        if ROSTER_PATH.is_file():
            return cls(json.loads(ROSTER_PATH.read_text(encoding="utf-8")))
        data = json.loads(DEFAULT_ROSTER_PATH.read_text(encoding="utf-8"))
        model = os.environ.get("LLT_MODEL", "").strip()
        if model:
            for key in ("stages", "resident_pair"):
                for spec in (data.get(key) or {}).values():
                    if spec.get("model") is not None:
                        spec["model"] = model
        return cls(data)

    # -- queries -----------------------------------------------------------

    def stage(self, name: str) -> StageSpec:
        try:
            return self.stages[name]
        except KeyError:
            raise KeyError(f"unknown stage {name!r}; known: {sorted(self.stages)}") from None

    @property
    def budget_mib(self) -> int:
        """VRAM actually available to models, after the desktop's share."""
        return self.total_mib - self.reserved_mib

    def footprint_mib(self, model: str) -> int:
        """Weights + KV cache for one model at the 8192 ctx everything is loaded at.

        Unknown models are costed pessimistically rather than as zero: an unknown
        model that is assumed free is exactly how you end up swapping to CPU.
        """
        weights = self.weights_mib.get(model)
        if weights is None:
            weights = max(self.weights_mib.values(), default=8574)
        return weights + self.kv_overhead_mib

    def fits_together(self, *models: str) -> bool:
        """Can these models all be resident at once without spilling to CPU?

        Under `exclusive_residency` the answer for two or more distinct models is
        always no, whatever the arithmetic says. That is the point: the policy is
        the constraint, so `swap_plan()` and the UI report what the loop will
        actually do rather than what the MiB would have allowed.
        """
        wanted = [m for m in dict.fromkeys(models) if m]
        if self.exclusive_residency and len(wanted) > 1:
            return False
        return sum(self.footprint_mib(m) for m in wanted) <= self.budget_mib

    def swap_plan(self) -> list[tuple[str, str, bool]]:
        """(from_stage, to_stage, costs_a_swap) for each handoff in one chunk.

        Used by the UI to show up front what the chosen policy will cost, instead
        of letting the user discover it one 40-second stall at a time.
        """
        out: list[tuple[str, str, bool]] = []
        seq = [s for s in STAGES if not self.stage(s).is_deterministic]
        for a, b in zip(seq, seq[1:]):
            ma, mb = self.stage(a).model, self.stage(b).model
            out.append((a, b, ma != mb and not self.fits_together(ma, mb)))
        return out

    def distinct_models(self) -> list[str]:
        seen = [s.model for s in self.stages.values() if s.model]
        return list(dict.fromkeys(seen))


def ensure_dirs() -> None:
    """Create the directories the app writes to. Safe to call repeatedly."""
    for d in (WORKSPACE, RUN_LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
