#!/usr/bin/env python3
r"""VRAM-aware model residency for the loop.

WHY THIS MODULE EXISTS
    ``local_llm.py:ensure_model_loaded()`` will JIT-load a model but it deliberately
    **warns instead of evicting** when other models are already resident -- a sound
    default for one-off delegation, where evicting someone else's model is rude.

    A stage loop under a `best_per_stage` roster is the opposite situation. It walks
    qwen3-vl-8b -> coder-14b -> deepseek-14b within a single chunk, and no two of
    those fit on a 12 GB card::

        coder-14b (8571) + deepseek-14b (8571) = 17142, against an 11588 MiB budget
        qwen3-vl  (5898) + coder-14b   (8571) = 14469, ditto

    Left alone, LM Studio answers that by offloading layers to CPU. Nothing errors;
    the stage just takes minutes instead of seconds, and the loop looks "slow" rather
    than misconfigured. So eviction is owned here, explicitly, and it is the price of
    the best-per-stage policy rather than a bug in it.

THE ONE RULE (2026-08-09: tightened when the builder became the 14b)
    Before a stage runs, EXACTLY ONE model is resident: the one it is about to use.

    This used to be conditional -- extras survived if the roster's arithmetic said
    they fit alongside the target. At 8.5 GB per stage model nothing fits alongside
    anything, so the only thing that clause could still keep was a stray loaded by
    some other tool sharing this GPU, and keeping one of those is pure downside.
    `Roster.exclusive_residency` (roster.json `vram.exclusive_residency`, or
    LLT_EXCLUSIVE=0) turns the old fits-together behaviour back on for a roster of
    genuinely small models; it does not need to be on for this one.

    Because eviction now means "everything else", `ensure()` re-reads residency after
    a swap and records anything that came back. A stray at that point is a live
    second model -- another process JIT-loaded one during our load -- and it is the
    difference between a 30-second stage and a five-minute one, so it is surfaced
    rather than assumed away.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field

from .config import Roster

# Must match _LMS_LOAD_CTX in local_llm.py (100000 since 2026-11-08); loading at
# a different size here silently changes how much context a role actually gets.
# 8192 until 2026-11-08: with Flint as the one shared model, an 8192 cold load
# here would also hand Hermes an 8k instance (its compression path has a hard
# 64K floor, see the hermes-agent-config notes).
LOAD_CTX = int(os.environ.get("LLT_LOAD_CTX", "100000"))

# Cold-load allowance, matching local_agents.json timeouts.load_s.
LOAD_TIMEOUT_S = int(os.environ.get("LLT_LOAD_TIMEOUT", "240"))


@dataclass
class SwapEvent:
    """One residency change, recorded so the UI can show what swapping costs."""

    target: str
    unloaded: list[str] = field(default_factory=list)
    loaded: bool = False
    seconds: float = 0.0
    skipped: bool = False
    error: str | None = None
    # Models still resident beside the target after an exclusive swap. Non-empty
    # means something outside this loop loaded a model while we were loading ours,
    # and the card is now oversubscribed. See the module docstring.
    strays: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        if self.error:
            return f"swap failed: {self.error}"
        if self.skipped:
            return "already resident"
        bits = []
        if self.unloaded:
            bits.append("unloaded " + ", ".join(self.unloaded))
        if self.loaded:
            bits.append(f"loaded {self.target}")
        line = f"{'; '.join(bits)} in {self.seconds:.1f}s"
        if self.strays:
            line += (
                " -- WARNING: not alone on the GPU, "
                + ", ".join(self.strays)
                + " still resident (expect CPU offload)"
            )
        return line


class ModelControl:
    """Serialised control over which models LM Studio has resident."""

    def __init__(self, roster: Roster, lms_bin: str | None = None):
        """`lms_bin=None` auto-detects; `lms_bin=""` explicitly disables residency
        control. The empty-string case matters: without it there is no way to say
        "do not touch the GPU", and a test or a dry run silently drives the real
        LM Studio instead."""
        self.roster = roster
        self._lms = shutil.which("lms") if lms_bin is None else (lms_bin or None)
        self._lock = threading.Lock()
        self.history: list[SwapEvent] = []
        # contextLength per resident id, from the most recent resident() read.
        self.last_contexts: dict[str, int] = {}

    # -- lms plumbing ------------------------------------------------------

    @property
    def available(self) -> bool:
        return bool(self._lms)

    def _run(self, args: list[str], timeout: int = 60) -> subprocess.CompletedProcess | None:
        """Run `lms <args>`. Never raises -- residency control is best-effort, and a
        missing/failed lms must degrade to 'let LM Studio JIT it', not crash the loop."""
        if not self._lms:
            return None
        try:
            return subprocess.run(
                [self._lms, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None

    def _ps_entries(self) -> list[dict]:
        """Raw `lms ps --json` entries (dicts), [] on any failure."""
        proc = self._run(["ps", "--json"], timeout=30)
        if proc is None or proc.returncode != 0:
            return []
        out = (proc.stdout or "").strip()
        if not out:
            return []
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return []
        if isinstance(data, list):
            entries = data
        elif isinstance(data, dict):
            entries = next(
                (v for k in ("models", "loaded", "data") for v in [data.get(k)] if isinstance(v, list)),
                [data],
            )
        else:
            entries = []
        return [e for e in entries if isinstance(e, dict)]

    @staticmethod
    def _entry_id(e: dict) -> str | None:
        for key in ("identifier", "modelKey", "model_key", "model", "name", "path"):
            v = e.get(key)
            if isinstance(v, str) and v:
                return v
        return None

    def resident(self) -> list[str]:
        """Model identifiers currently loaded, via `lms ps --json`.

        Also records each entry's `contextLength` in `self.last_contexts` from the
        SAME read, so `ensure()` can spot an undersized instance without paying a
        second `lms ps` (the skip path must stay at one subprocess).
        """
        ids: list[str] = []
        ctxs: dict[str, int] = {}
        for e in self._ps_entries():
            mid = self._entry_id(e)
            if not mid:
                continue
            ids.append(mid)
            ctx = e.get("contextLength")
            if isinstance(ctx, int) and ctx > 0:
                ctxs[mid] = ctx
        self.last_contexts = ctxs
        return ids

    def resident_contexts(self) -> dict[str, int]:
        """Identifier -> loaded context length, for entries that report one.

        `lms ps --json` carries `contextLength` (checked 2026-11-08: Flint loaded
        with `-c 64000` reports 64000). Used to catch a model that is resident but
        was loaded SMALLER than LOAD_CTX, e.g. by LM Studio JIT or a manual load.
        """
        self.resident()
        return dict(self.last_contexts)

    @staticmethod
    def _matches(model: str, resident_id: str) -> bool:
        """Tolerate publisher-prefixed ids ('qwen/qwen3.5-9b') vs bare ones, the same
        two-way substring match local_llm.py uses, so the two agree on residency."""
        a, b = (model or "").lower(), (resident_id or "").lower()
        return bool(a) and bool(b) and (a == b or a in b or b in a)

    def is_resident(self, model: str, resident: list[str] | None = None) -> bool:
        pool = self.resident() if resident is None else resident
        return any(self._matches(model, r) for r in pool)

    # -- the interesting part ---------------------------------------------

    def ensure(self, model: str | None, keep: tuple[str, ...] = ()) -> SwapEvent:
        """Make `model` the resident model, evicting everything else.

        Under `exclusive_residency` (the default) that is the whole contract: one
        model, the one about to run. `keep` is accepted and IGNORED in that mode --
        the parameter stays because the engine passes the next stage's model and the
        non-exclusive path still honours it.

        With exclusivity off, `keep` names models we would rather not evict
        (typically the next stage's model). They survive only if the roster's VRAM
        arithmetic says they fit together with the target; otherwise the target wins,
        because the target is what is about to run.
        """
        if not model:
            return SwapEvent(target="", skipped=True)

        with self._lock:
            started = time.monotonic()
            ev = SwapEvent(target=model)

            if not self.available:
                # No lms CLI: local_llm.py's HTTP layer will still load-and-retry.
                ev.skipped = True
                self.history.append(ev)
                return ev

            resident = self.resident()
            exclusive = getattr(self.roster, "exclusive_residency", True)

            # Decide who may stay. Exclusive: nobody but the target.
            survivors: list[str] = [r for r in resident if self._matches(model, r)]

            if not exclusive:
                # The old rule, kept for a roster of models that genuinely share a
                # card: the target, plus as many resident models as still fit in the
                # budget beside it, `keep`-listed ones first.
                #
                # Evicting anything that merely *isn't wanted next* is what an even
                # earlier version did, and it was measurably wrong. Under the
                # best_per_stage roster of the time the loop went research(qwen3-vl)
                # -> build(coder-7b), where the two fit together; but build passes
                # keep=(deepseek,) because review is next, so qwen3-vl was evicted
                # for no gain -- deepseek cannot fit beside the coder whatever we
                # unload. The next chunk's research then paid to load it back.
                # Measured: 52s of a 134s run was that churn, with review never
                # running. That is the failure this branch still guards against;
                # with the 14b builder no pair fits, so the branch is inert on the
                # current roster and exclusivity is the cheaper rule.
                budget_left = self.roster.budget_mib - self.roster.footprint_mib(model)
                others = [r for r in resident if r not in survivors]
                others.sort(key=lambda r: 0 if any(self._matches(k, r) for k in keep) else 1)
                for r in others:
                    cost = self.roster.footprint_mib(r)
                    if cost <= budget_left:
                        survivors.append(r)
                        budget_left -= cost

            # A target resident at a SMALLER context than LOAD_CTX is not good
            # enough: reusing it would silently hand the build (and Hermes, which
            # shares the instance) that smaller window. Evict it and reload.
            ctxs = self.last_contexts  # filled by the resident() read above
            undersized = [
                r for r in survivors
                if self._matches(model, r) and 0 < ctxs.get(r, LOAD_CTX) < LOAD_CTX
            ]
            if undersized:
                survivors = [r for r in survivors if r not in undersized]

            evict = [r for r in resident if r not in survivors]
            already = self.is_resident(model, survivors)

            if already and not evict:
                ev.skipped = True
                ev.seconds = time.monotonic() - started
                self.history.append(ev)
                return ev

            for victim in evict:
                proc = self._run(["unload", victim], timeout=60)
                if proc is not None and proc.returncode == 0:
                    ev.unloaded.append(victim)

            if not already:
                proc = self._run(
                    ["load", model, "-c", str(LOAD_CTX), "-y"], timeout=LOAD_TIMEOUT_S
                )
                if proc is None:
                    ev.error = "lms load could not be attempted"
                elif proc.returncode != 0:
                    ev.error = (proc.stderr or proc.stdout or "").strip()[:200] or "lms load failed"
                else:
                    ev.loaded = True

            # Verify the one rule actually holds. Only after a real swap: the skip
            # path above already established it, and `lms ps` is a subprocess we do
            # not want on the hot path for nothing. A stray here is another process
            # on this box having loaded a model while we were loading ours -- the
            # loop cannot evict it safely mid-call, so it is reported, not fixed.
            if exclusive and not ev.error:
                ev.strays = [r for r in self.resident() if not self._matches(model, r)]

            ev.seconds = time.monotonic() - started
            self.history.append(ev)
            return ev

    def unload_all(self) -> list[str]:
        """Free the GPU. Called on shutdown so the card is not left holding 9 GB."""
        with self._lock:
            resident = self.resident()
            if not resident:
                return []
            self._run(["unload", "--all"], timeout=90)
            return resident

    # -- reporting ---------------------------------------------------------

    def vram_report(self) -> dict:
        """What is resident and what it costs, for the UI sidebar.

        `over` is deliberately true when a second model is resident under exclusive
        residency even if the MiB still add up, because that is the state that makes
        the next 8.5 GB load spill to CPU.
        """
        resident = self.resident()
        used = sum(self.roster.footprint_mib(r) for r in resident)
        exclusive = getattr(self.roster, "exclusive_residency", True)
        crowded = exclusive and len(resident) > 1
        return {
            "resident": resident,
            "used_mib": used,
            "budget_mib": self.roster.budget_mib,
            "exclusive": exclusive,
            "crowded": crowded,
            "over": used > self.roster.budget_mib or crowded,
        }

    def total_swap_seconds(self) -> float:
        return sum(e.seconds for e in self.history if not e.skipped)
