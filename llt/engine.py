#!/usr/bin/env python3
r"""The loop.

    plan once, then per chunk:  research -> build -> validate -> review

and the only two ways out of a chunk are **sealed** (its own tests actually passed
on this machine) or **blocked** (it failed `max_build_attempts` times and is now a
human's problem). There is deliberately no third outcome where a chunk is accepted
because the review liked it -- see stages.run_validate.

RETRY SHAPE
    A failed validation feeds the *real* failure output into review, and review's
    diagnosis into the next build. That ordering is the point: the reviewer is
    reading pytest's actual words, not predicting what might be wrong, which is the
    one job a small reasoning model is reliably good at.

BLOCKING RATHER THAN GRINDING
    An unattended loop that retries forever burns a night and produces nothing. At
    `max_build_attempts` the chunk parks with its last error intact and the loop
    moves on, so the morning's question is "why is chunk 4 blocked" -- which the
    events table answers -- rather than "what happened".
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import inspect
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import fault_localize, progress, retry_policy, stages
from .backend import ModelBackend
from .config import RUN_LOG_DIR, Roster, ensure_dirs, stale_sources
from .llm import LocalLLMError
from .modelctl import ModelControl
from .sandbox import Project, slug
from .state import Chunk, Store

Listener = Callable[[dict], None]


@dataclass
class EngineStatus:
    run_id: int | None = None
    goal: str = ""
    project: str = ""
    state: str = "idle"          # idle | planning | running | paused | done | error
    chunk_idx: int = 0
    chunk_total: int = 0
    chunk_name: str = ""
    stage: str = ""
    model: str = ""
    attempt: int = 0


class Engine:
    def __init__(
        self,
        roster: Roster | None = None,
        store: Store | None = None,
        modelctl: ModelControl | None = None,
        listener: Listener | None = None,
        plan_prompt: str | None = None,
        max_chunks: int | None = None,
        keep_paths: bool = False,
        backend: ModelBackend | None = None,
        fixed_plan: list[dict] | None = None,
    ):
        ensure_dirs()
        self.roster = roster or Roster.load()
        self.store = store or Store()
        self.modelctl = modelctl or ModelControl(self.roster)
        self.listeners: list[Listener] = [listener] if listener else []
        self.plan_prompt = plan_prompt
        self.max_chunks = max_chunks
        # None means "use stages.DEFAULT_BACKEND" -- resolved per call in
        # stages.py, not here, so a stage left unconfigured keeps calling
        # `local_llm.py` exactly as every stage does today.
        self.backend = backend
        # True when chunks edit files in an existing repository rather than
        # generating fresh ones into a flat workspace. See stages.run_plan.
        self.keep_paths = bool(keep_paths)
        # A caller that already knows the decomposition (the Kanban adapter, for
        # a card whose spec test is fixed and whose module is one file) passes it
        # here and the model plan call is skipped. Everything after planning --
        # sanitize_plan, add_chunks, the build loop -- is unchanged.
        self.fixed_plan = [dict(c) for c in fixed_plan] if fixed_plan else None

        self.status = EngineStatus()
        self.project: Project | None = None
        self._resume = asyncio.Event()
        self._resume.set()
        self._stop = False
        self._task: asyncio.Task | None = None
        self.log_dir: Path | None = None
        # chunk.id -> the best-scoring draft that chunk produced (see
        # `_note_best_draft`); written out when the chunk blocks.
        self._best_drafts: dict[int, dict] = {}

    # -- events ------------------------------------------------------------

    def subscribe(self, fn: Listener) -> None:
        self.listeners.append(fn)

    def emit(self, kind: str, **fields) -> None:
        payload = {"kind": kind, "at": time.time(), **fields}
        for fn in list(self.listeners):
            try:
                fn(payload)
            except Exception:
                pass  # a broken listener must never take the loop down

    # -- control -----------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def pause(self) -> None:
        """Finish the stage in flight, then hold. Killing a stage mid-generation
        would orphan an inflight marker and a loaded model, so we never do that."""
        self._resume.clear()
        if self.status.state == "running":
            self.status.state = "paused"
        self.emit("control", action="pause")

    def resume(self) -> None:
        self._resume.set()
        if self.status.state == "paused":
            self.status.state = "running"
        self.emit("control", action="resume")

    def stop(self) -> None:
        self._stop = True
        self._resume.set()
        self.emit("control", action="stop")

    async def _gate(self) -> bool:
        """Honour pause/stop between stages. False means 'stop now'."""
        await self._resume.wait()
        return not self._stop

    # -- model residency ---------------------------------------------------

    async def _ensure_model(self, stage_name: str, next_stage: str | None) -> float:
        spec = self.roster.stage(stage_name)
        if spec.is_deterministic or not spec.model:
            return 0.0
        # Who we would rather not evict. Empty under exclusive residency, which is
        # the default and which ignores it anyway -- computing it there would only
        # suggest the loop keeps two models up. See modelctl's module docstring.
        keep: tuple[str, ...] = ()
        if next_stage and not self.roster.exclusive_residency:
            nxt = self.roster.stage(next_stage)
            if nxt.model and nxt.model != spec.model:
                keep = (nxt.model,)
        ev = await asyncio.to_thread(self.modelctl.ensure, spec.model, keep)
        if not ev.skipped or ev.error:
            self.emit(
                "swap", model=spec.model, seconds=ev.seconds,
                detail=ev.summary, error=ev.error,
            )
        return ev.seconds

    # -- run ---------------------------------------------------------------

    async def start(self, goal: str, project_name: str | None = None,
                    project: Project | None = None,
                    log_dir: Path | None = None) -> int:
        """Plan a goal into chunks and create the run. Does not start building.

        `project` lets a caller (the Kanban adapter) supply a write jail
        already pointed at a git worktree. When omitted, a fresh sandbox is
        created under `workspace/` as before.
        """
        goal = goal.strip()
        if not goal:
            raise ValueError("goal is empty")

        name = slug(project_name or goal)
        self.project = project or Project(name)
        self.log_dir = Path(log_dir) if log_dir else (RUN_LOG_DIR / name)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.status = EngineStatus(
            goal=goal, project=name, state="planning", chunk_total=0
        )
        self.emit("run_start", goal=goal, project=name, policy=self.roster.policy)

        # Warn BEFORE spending a model second. A stale process silently runs code
        # you have already changed, and every symptom then points at the models.
        loaded, on_disk, stale = stale_sources()
        if stale:
            self.emit(
                "stale_source", loaded=loaded, on_disk=on_disk,
                detail=(
                    f"this process loaded llt/ at {loaded} but the files on disk are "
                    f"now {on_disk}. Python binds imports at startup, so THIS RUN WILL "
                    f"USE THE OLD CODE. Restart before trusting the result."
                ),
            )

        run_id = self.store.create_run(
            goal, name, self.roster.policy,
            contract=self.roster.contract.name, source_hash=loaded,
        )
        self.status.run_id = run_id

        if self.fixed_plan is not None:
            self.store.log(
                run_id, "plan", "fixed",
                detail=f"{len(self.fixed_plan)} chunk(s) supplied by the caller; "
                       "model plan call skipped",
            )
            self.emit("stage_end", stage="plan", ok=True, seconds=0.0,
                      detail="fixed plan")
            return self._seed_chunks(run_id, self.fixed_plan)

        spec = self.roster.stage("plan")
        self.status.stage, self.status.model = "plan", spec.model or ""
        swap_s = await self._ensure_model("plan", "research")
        self.emit("stage_start", stage="plan", model=spec.model)

        try:
            result = await asyncio.to_thread(
                stages.run_plan, spec, goal, self.log_dir, self.roster.contract,
                self.roster.allow_infeasible_verdict,
                self.max_chunks, self.plan_prompt, self.keep_paths,
                **self._backend_kwargs(),
            )
        except LocalLLMError as e:
            self.status.state = "error"
            self.store.log(run_id, "plan", "error", detail=str(e))
            self.emit("stage_end", stage="plan", ok=False, detail=str(e))
            raise

        self.store.log(
            run_id, "plan", "ok" if result.ok else "fail",
            model=result.model, seconds=result.seconds, swap_s=swap_s,
            detail=result.detail,
        )
        self._record_call(run_id, result)
        self.emit(
            "stage_end", stage="plan", ok=result.ok,
            seconds=result.seconds, detail=result.detail,
        )
        if not result.ok:
            self.status.state = "error"
            # A goal the planner judged impossible is not a planning failure, and
            # must not be retried into one. Run 3 decomposed a goal needing web3,
            # a live RPC and secp256k1 into four chunks and spent 27.9 minutes
            # discovering that one chunk at a time.
            if result.payload == "infeasible":
                self.store.set_run_status(run_id, "infeasible")
                # Name the profiles that would actually allow this. Run 5 refused a
                # goal in 4.1s under `strict` while `defi_live` -- written for exactly
                # that goal -- sat unselected in the same file, and the message said
                # only "widen allow_imports". A refusal that does not name the
                # remedy it already has is a dead end dressed up as a diagnosis.
                others = [p for p in self.roster.contract_profiles
                          if p != self.roster.contract.name]
                self.emit(
                    "infeasible", goal=goal, detail=result.detail,
                    contract=self.roster.contract.name, alternatives=others,
                )
                raise stages.InfeasibleGoal(result.detail)
            self.store.set_run_status(run_id, "failed")
            raise LocalLLMError(f"planning failed: {result.detail}")

        return self._seed_chunks(run_id, result.payload)  # type: ignore[arg-type]

    def _seed_chunks(self, run_id: int, payload: list[dict]) -> int:
        """Sanitize a plan, store its chunks and leave the run paused."""
        # The contract applies to the PLAN, not only to the code. Run 10's chunk 2
        # was told to assert `0x1F98431c...` -- Uniswap V3's factory on Ethereum --
        # as the PancakeSwap factory on BSC, while the real one sat in the same
        # contract's reference_facts. Satisfying that acceptance criterion required
        # writing a literal `require_known_addresses` must refuse, so the chunk was
        # unwinnable before a single line was built.
        specs, redacted = stages.sanitize_plan(payload, self.roster.contract)
        if redacted:
            self.store.log(
                run_id, "plan", "redacted", detail="\n".join(redacted),
            )
            self.emit("plan_redacted", items=redacted)

        chunks = self.store.add_chunks(run_id, specs)
        self.status.chunk_total = len(chunks)
        self.status.state = "paused"
        self.store.set_run_status(run_id, "planned")
        self.emit("planned", chunks=[{"idx": c.idx, "name": c.name, "module": c.module} for c in chunks])
        return run_id

    def attach(self, run_id: int) -> None:
        """Re-attach to an existing run (the TUI was closed and reopened)."""
        row = self.store.get_run(run_id)
        if row is None:
            raise KeyError(f"no run {run_id}")
        self.project = Project(row["project"])
        self.log_dir = RUN_LOG_DIR / row["project"]
        chunks = self.store.chunks(run_id)
        self.status = EngineStatus(
            run_id=run_id, goal=row["goal"], project=row["project"],
            state="paused", chunk_total=len(chunks),
        )
        self.emit("attached", run_id=run_id, goal=row["goal"], project=row["project"])

    def start_loop(self) -> asyncio.Task:
        """Begin building in the background. Returns the task driving the loop."""
        if self.busy:
            raise RuntimeError("loop already running")
        self._stop = False
        self._resume.set()
        self._task = asyncio.create_task(self._loop())
        return self._task

    async def _loop(self) -> None:
        assert self.status.run_id is not None
        run_id = self.status.run_id
        self.status.state = "running"
        self.store.set_run_status(run_id, "running")

        consecutive_blocks = 0
        halted = ""
        try:
            # INSIDE the try, and it must stay there. `start_loop` creates a bare
            # task that nobody awaits, so anything raised outside this handler is
            # swallowed into an unretrieved-task warning the TUI never shows: the
            # run would sit at `running` with the log stopped dead after
            # "building". The handler below is the only thing that turns a crash
            # into a visible failed run, which is why no setup work belongs above
            # it -- and preflight touches the filesystem, so it can genuinely fail
            # (a a synced folder sync lock on this machine is enough).
            #
            # The workspace outlives the run that wrote it, so establish what this
            # run is starting from before spending a model second on it: run 10
            # inherited a placeholder-bearing `swap.py` from a run that died
            # mid-chunk and failed every chunk on it. No model, no attempt charged.
            assert self.project is not None
            if not self.project.quarantine_enabled:
                # A Kanban worktree is a real repository. Preflight's sweep
                # would quarantine inherited files into `_blocked/` -- which
                # the board's scope check then treats as a safety event.
                pre = stages.Preflight()
            else:
                pre = await asyncio.to_thread(
                    stages.run_preflight, self.project, self.roster.contract,
                    self._preflight_protected(run_id),
                )
            if not pre.clean:
                self.store.log(run_id, "preflight", "swept", detail=pre.summary())
                self.emit(
                    "preflight", swept=list(pre.swept), kept=list(pre.kept),
                    detail=pre.summary(),
                )

            while True:
                if not await self._gate():
                    break
                chunk = self.store.next_chunk(run_id)
                if chunk is None:
                    break
                outcome = await self._run_chunk(chunk)
                if outcome == "blocked":
                    consecutive_blocks += 1
                    limit = self.roster.max_consecutive_blocks
                    if limit and consecutive_blocks >= limit:
                        # Run 3 blocked all four chunks for the same structural
                        # reason and spent ~15 minutes proving it twice more. Once
                        # the pattern is established, more chunks is more evidence
                        # for a conclusion already reached.
                        halted = (
                            f"halted after {consecutive_blocks} consecutive blocked "
                            f"chunks -- the failures are structural, not per-chunk. "
                            f"Check the goal against the contract before re-running."
                        )
                        self.store.log(run_id, "loop", "halted", detail=halted)
                        self.emit("halted", reason=halted, blocked=consecutive_blocks)
                        break
                elif outcome == "sealed":
                    consecutive_blocks = 0
        except Exception as e:  # noqa: BLE001 - the loop must report, not vanish
            self.status.state = "error"
            self.store.log(run_id, "loop", "error", detail=repr(e))
            self.emit("error", detail=repr(e))
            # A run that dies mid-chunk leaves that chunk `active` and its files in
            # the workspace, because quarantine only ever ran from _block_chunk.
            # That is exactly how run 4 armed the trap run 10 walked into. Close the
            # books here rather than leaving debris for a future run to inherit.
            #
            # Guarded: cleanup that raises inside the handler would skip the
            # set_run_status below and leave the run reading `running` forever --
            # trading a reported failure for an invisible one, which is the exact
            # bargain this handler exists to refuse.
            try:
                self._reconcile_active(run_id, f"the run ended with an error: {e!r}")
            except Exception as cleanup_error:  # noqa: BLE001
                self.store.log(
                    run_id, "loop", "error",
                    detail=f"cleanup after {e!r} also failed: {cleanup_error!r}",
                )
            self.store.set_run_status(run_id, "failed")
            return

        prog = self.store.progress(run_id)
        finished = prog["sealed"] + prog["blocked"] == prog["total"]
        # A run where every chunk blocked is not "done". Run 3 recorded `done` with
        # 0 of 4 sealed, so the one field you read the next morning to answer "did it
        # work" answered yes. Nothing produced is a failed run, whatever the reason.
        if halted or (finished and prog["sealed"] == 0 and prog["total"]):
            status, state = "failed", "error"
        elif finished:
            status, state = "done", "done"
        else:
            status, state = "stopped", "paused"
        self.status.state = state
        self.status.stage = ""
        self.store.set_run_status(run_id, status)
        self.emit("run_end", **prog, stopped=self._stop, status=status, halted=halted)

    # -- one chunk ---------------------------------------------------------

    def _backend_kwargs(self) -> dict:
        """The `backend=` kwarg to add to a stage call, or nothing at all.

        Omitted (not `backend=None`) when no backend was configured, so an
        unconfigured Engine -- every existing caller, and most of this suite's
        fakes for `stages.run_build`/etc, which do not declare a `backend`
        parameter -- calls stage functions with EXACTLY today's argument list.
        Only a caller that actually passed `backend=` to `Engine(...)` sees the
        keyword added.
        """
        return {"backend": self.backend} if self.backend is not None else {}

    async def _stage_call(
        self, run_id: int, chunk: Chunk, stage: str, fn, *args, **kwargs,
    ) -> stages.StageResult:
        """Run one model stage so that its failure cannot take the run down.

        WHY THIS IS NOT A BARE `to_thread`
            `llm.call` raises `LocalLLMError` whenever local_llm exits non-zero, and
            a timeout is a non-zero exit. In run 4 that exception unwound out of
            `_run_chunk`, hit the loop's generic handler, and ended a 23-minute run
            over ONE slow review. A stage that cannot produce output is a failed
            stage -- the loop already knows how to carry on from one of those.

        The exception is recorded, not swallowed: it lands in `events` as a failed
        stage and is emitted, so `why <n>` still shows what happened.
        """
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except LocalLLMError as e:
            detail = f"{stage} call failed: {e}"
            self.emit("stage_error", stage=stage, chunk=chunk.idx, detail=detail)
            return stages.StageResult(stage, False, detail[:4000], 0.0, "")

    def _fingerprint(self, files: list[str]) -> str:
        """Content hash of what a build attempt actually wrote."""
        h = hashlib.sha256()
        for rel in sorted(files):
            h.update(rel.encode("utf-8"))
            try:
                h.update(self.project.read(rel).encode("utf-8"))  # type: ignore[union-attr]
            except (OSError, ValueError):
                h.update(b"<unreadable>")
        return h.hexdigest()

    # Debris sweeps per validate call. More than one means a file was swept and the
    # next pass found another; a handful is generous and the bound stops a
    # pathological workspace from spinning here.
    MAX_DEBRIS_SWEEPS = 4

    def _protected_files(self, run_id: int) -> set[str]:
        """Files owned by chunks that have already sealed in this run.

        A sealed chunk passed the gate. If a finding now points at one of its files
        the contract moved under it, and sweeping it would delete verified work to
        make a later chunk go green -- the one thing this project will not do.
        """
        out: set[str] = set()
        for c in self.store.chunks(run_id):
            if c.status == "sealed" and c.module:
                out.update(self.project.chunk_files(c.module))  # type: ignore[union-attr]
        return out

    def _reconcile_active(self, run_id: int, why: str) -> list[str]:
        """Close the books on a chunk that was in flight when the run died.

        Marks it blocked and quarantines its files. Without this the chunk stays
        `active` forever -- so `progress()` counts it as neither sealed nor blocked,
        `why <n>` shows a chunk that is not running, and, worst of all, its files
        stay loose in the workspace where the NEXT run inherits them.
        """
        moved: list[str] = []
        for c in self.store.chunks(run_id):
            if c.status != "active":
                continue
            self.store.update_chunk(
                c.id, status="blocked",
                last_error=(c.last_error or "") + f"\n{why}",
            )
            self.store.set_call_outcome(c.id, "blocked")
            if self.project is not None and c.module:
                moved += self._clear_chunk_files(c.module)[0]
            self.store.log(
                run_id, "chunk", "blocked", chunk_id=c.id,
                detail=f"left in flight; {why}",
            )
        if moved:
            self.emit("reconciled", quarantined=moved, detail=why)
        return moved

    def _preflight_protected(self, run_id: int) -> set[str]:
        """What the opening sweep must not touch.

        Sealed work, plus the files of a chunk that was in flight when the process
        last stopped -- resuming a paused run must find its own half-finished chunk
        where it left it. A `pending` chunk has written nothing, so its module name
        must not shield a same-named file that some earlier run left behind.
        """
        out = self._protected_files(run_id)
        for c in self.store.chunks(run_id):
            if c.status == "active" and c.module:
                out.update(self.project.chunk_files(c.module))  # type: ignore[union-attr]
        return out

    async def _validate(
        self, run_id: int, chunk: Chunk, owned: list[str], contract,
    ) -> stages.StageResult:
        """Run the gate, resolving inherited debris instead of blaming the chunk.

        A Debris verdict means every finding is in a file this chunk did not write
        and cannot write. Sweeping it and re-validating is the correct response;
        charging the chunk an attempt for it is what killed run 10. The sweep costs
        no model call and no attempt.
        """
        assert self.project is not None
        protected = self._protected_files(run_id)
        for _ in range(self.MAX_DEBRIS_SWEEPS):
            v = await asyncio.to_thread(
                stages.run_validate, self.project, chunk, contract, owned
            )
            debris = stages.as_debris(v)
            if debris is None:
                self._record(run_id, chunk, v, 0.0)
                return v

            targets = [
                rel for f in debris.files
                for rel in self.project.related(f)
                if rel not in protected
            ]
            moved = self.project.quarantine(list(dict.fromkeys(targets)))
            stuck = [f for f in debris.files if f in protected]
            detail = (
                f"validation failed only in files chunk {chunk.idx} does not own "
                f"({', '.join(debris.files)}) -- inherited from an earlier run. "
                + (f"Quarantined {moved}; re-validating." if moved else "")
                + (f" NOT swept (a sealed chunk owns them): {stuck}." if stuck else "")
                + "\n" + debris.text()
            )
            self.store.log(
                run_id, "validate", "debris", chunk_id=chunk.id, detail=detail,
            )
            self.emit(
                "debris", chunk=chunk.idx, files=list(debris.files),
                quarantined=moved, protected=stuck, detail=detail,
            )
            if not moved:
                # Nothing could be swept, so the next pass would find the same thing.
                # Report it as the failure it is rather than loop.
                self._record(run_id, chunk, v, 0.0)
                return v

        self._record(run_id, chunk, v, 0.0)
        return v

    async def _review(
        self, run_id: int, chunk: Chunk, v: stages.StageResult, attempt: int, contract,
        history: list[str] | None = None,
    ) -> str:
        """Ask the reviewer to diagnose a validation result. Returns its text."""
        rspec = self.roster.stage("review")
        swap_s = await self._ensure_model("review", "build" if not v.ok else "research")
        self._enter("review", rspec.model, chunk, attempt=attempt)
        extra_kw = dict(self._backend_kwargs())
        if history:
            try:
                rparams = inspect.signature(stages.run_review).parameters
                if "history" in rparams or any(
                    p.kind is p.VAR_KEYWORD for p in rparams.values()
                ):
                    extra_kw["history"] = list(history)
            except (TypeError, ValueError):
                pass
        rv = await self._stage_call(
            run_id, chunk, "review",
            stages.run_review, rspec, chunk, self.project, v, self.log_dir, contract,
            **extra_kw,
        )
        self._record(run_id, chunk, rv, swap_s)
        text = str(rv.payload or "") if rv.ok else ""
        self.store.update_chunk(chunk.id, review=text[:8000])
        return text

    def _clear_chunk_files(self, module: str) -> tuple[list[str], list[str]]:
        """Undo a failed chunk's files without destroying sealed work.

        A file that an already-sealed chunk owns goes back to its bytes at that
        seal; only the rest are quarantined (or reverted, in a Kanban worktree).
        Returns (quarantined, restored_to_sealed).
        """
        assert self.project is not None
        files = self.project.chunk_files(module)
        keep = [f for f in files if self.project.is_sealed(f)]
        restored = self.project.restore_sealed(keep)
        moved = self.project.quarantine([f for f in files if f not in keep])
        return moved, restored

    def _block_chunk(
        self, run_id: int, chunk: Chunk, attempts: int, failure: str, reason: str,
    ) -> str:
        """Park a chunk for a human, keeping its evidence and freeing the run.

        Quarantine comes first. A chunk that fails at import or collection time
        takes the whole pytest session down with it, so leaving its files in place
        would fail every later chunk for a reason that has nothing to do with them.
        """
        moved, kept = self._clear_chunk_files(chunk.module)
        best = self._save_best_draft(chunk)
        self.store.update_chunk(chunk.id, status="blocked")
        self.store.set_call_outcome(chunk.id, "blocked")
        self.emit(
            "chunk_blocked", idx=chunk.idx, name=chunk.name, attempts=attempts,
            detail=failure[:2000], quarantined=moved, restored_to_sealed=kept,
            reason=reason, best_draft=best,
        )
        self.store.log(
            run_id, "chunk", "blocked", chunk_id=chunk.id,
            detail=f"{reason}; quarantined {moved} to keep later chunks "
                   f"runnable"
                   + (f"; restored {kept} to their last sealed bytes" if kept else "")
                   + (f"; best draft ({best['passed']} of {best['total']} tests) "
                      f"saved to {best['dir']}" if best else "")
                   + f"\n{failure[:3000]}",
        )
        return "blocked"

    def _note_best_draft(self, chunk: Chunk, score: "progress.Score",
                         files: list[str], attempt: int, review: str = "") -> None:
        """Remember this build's files if they are the chunk's best draft so far.

        project-d/t09, 2026-11-21: attempt 1 held a 19-of-20 draft for
        five builds, then its last build did not compile and the block reverted
        the tree -- the next attempt started from nothing at 15 of 20. Keeping
        the best bytes (not the last) is what lets the next attempt, or the
        Claude fallback, start where the model actually got to.
        """
        if self.project is None or not files:
            return
        prev = self._best_drafts.get(chunk.id)
        prev_score = prev["score"] if prev else None
        # A tie keeps the earlier draft, unless only the new one has a review:
        # a review is only useful next to the code it describes.
        reviewed_tie = bool(
            prev and score.collected and score.passed == prev_score.passed
            and review.strip() and not prev["review"])
        if not progress.better(score, prev_score) and not reviewed_tie:
            return
        read_only = set(self.project.read_only_tests()) \
            if hasattr(self.project, "read_only_tests") else set()
        texts: dict[str, str] = {}
        for rel in files:
            if rel in read_only:
                continue
            try:
                texts[rel] = self.project.read(rel)
            except Exception:  # noqa: BLE001 -- a vanished file is just not kept
                continue
        if texts:
            self._best_drafts[chunk.id] = {
                "score": score, "files": texts, "attempt": attempt,
                "review": review.strip(),
            }

    def _note_draft_review(self, chunk: Chunk, review: str) -> None:
        """Attach a late review to the best draft if the tree still holds that draft."""
        best = self._best_drafts.get(chunk.id)
        if not best or not review.strip() or self.project is None:
            return
        try:
            same = all(self.project.read(rel) == text for rel, text in best["files"].items())
        except Exception:  # noqa: BLE001 -- a vanished file is not that draft
            return
        if same:
            best["review"] = review.strip()

    def _save_best_draft(self, chunk: Chunk) -> dict | None:
        """Write a blocked chunk's best draft under `log_dir/best_draft/`.

        Returns the summary the `chunk_blocked` event carries, or None when the
        chunk never produced a draft that ran. The draft is evidence and a seed,
        never put back in the tree here: the block's revert must still leave
        later chunks runnable.
        """
        best = self._best_drafts.get(chunk.id)
        if not best or self.log_dir is None:
            return None
        score: progress.Score = best["score"]
        out_dir = Path(self.log_dir) / "best_draft"
        try:
            for rel, text in best["files"].items():
                target = out_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")
            summary = {
                "chunk": chunk.idx, "module": chunk.module,
                "attempt": best["attempt"],
                "passed": score.passed, "failed": score.failed,
                "total": score.total, "failing": list(score.failing),
                "files": sorted(best["files"]), "dir": str(out_dir),
                "review": best["review"][:4000],
            }
            (out_dir / "best_draft.json").write_text(
                json.dumps(summary, indent=2), encoding="utf-8")
        except OSError:
            return None
        return summary

    async def _run_chunk(self, chunk: Chunk) -> str:
        """Drive one chunk. Returns 'sealed', 'blocked' or 'stopped'."""
        run_id = self.status.run_id
        assert run_id is not None and self.project is not None
        contract = self.roster.contract
        self.status.chunk_idx = chunk.idx
        self.status.chunk_name = chunk.name
        self.emit("chunk_start", idx=chunk.idx, name=chunk.name, module=chunk.module)
        self.store.update_chunk(chunk.id, status="active")

        # --- research (once per chunk; a retry re-uses these notes) -------
        research = chunk.research
        skip_research = retry_policy.should_skip_research(
            is_single_chunk=(len(self.store.chunks(run_id)) == 1),
            has_read_only_tests=bool(
                getattr(self.project, "read_only_tests", lambda: ())()),
            is_splice=bool(chunk.module in getattr(self.project, "splice_targets", {})),
        )
        if skip_research and not research:
            self.store.log(
                run_id, "research", "skipped", chunk_id=chunk.id,
                detail="skipped",
            )
            self.emit("stage_skipped", stage="research", chunk=chunk.idx,
                      detail="skipped")
        elif not research:
            if not await self._gate():
                return "stopped"
            spec = self.roster.stage("research")
            swap_s = await self._ensure_model("research", "build")
            self._enter("research", spec.model, chunk)
            r = await self._stage_call(
                run_id, chunk, "research",
                stages.run_research, spec, self.status.goal, chunk, self.project,
                self.log_dir, contract, **self._backend_kwargs(),
            )
            self._record(run_id, chunk, r, swap_s)
            research = str(r.payload or "") if r.ok else ""
            self.store.update_chunk(chunk.id, research=research[:8000])

        failure, diagnosis = "", ""
        # Keep the last real validation failure and diagnosis across mechanical
        # build/patch failures so a skipped/no-op patch never wipes out the test
        # assertion context (`project-e/t02` amnesia bug).
        active_val_failure, active_val_diagnosis = "", ""
        # Every diagnosis so far, so attempt 3 knows what attempts 1 and 2 tried.
        history: list[str] = []
        last_fingerprint = ""
        # The last validate result, kept so a stagnant rebuild can be diagnosed
        # from it, and a latch so that costs at most one extra review per chunk.
        last_validate: stages.StageResult | None = None
        escalated = False
        # The failing test ids of the previous validate, and how many builds in
        # a row have failed exactly that set (see roster.stuck_after_builds).
        last_failing: tuple[str, ...] = ()
        stuck_streak = 0
        # The files this chunk answers for. Seeded from the names run_build will use
        # and replaced by what it actually wrote.
        owned: list[str] = list(self.project.chunk_files(chunk.module))

        while True:
            if not await self._gate():
                return "stopped"

            attempts = chunk.attempts + 1
            if attempts > self.roster.max_build_attempts:
                return self._block_chunk(
                    run_id, chunk, attempts - 1, failure,
                    f"gave up after {attempts - 1} attempts",
                )

            # --- build ---------------------------------------------------
            spec = self.roster.stage("build")
            best_prev = self._best_drafts.get(chunk.id)
            is_patch = bool(
                getattr(self.project, "is_auto_patch_target", lambda _m: False)(
                    chunk.module))
            has_passing_draft = bool(best_prev and best_prev["score"].passed > 0)
            last_compiled = bool(
                last_validate is not None
                and not stages.is_self_explanatory(last_validate.detail)
                and (
                    "pytest exited 1:" in (last_validate.detail or "")
                    or "dotnet test" in (last_validate.detail or "")
                    or "node --test" in (last_validate.detail or "")
                    or "collected" in (last_validate.detail or "")
                )
            )
            plan = retry_policy.next_attempt_plan(
                attempts,
                best_prev["score"].passed if best_prev else 0,
                best_prev["score"].failed if best_prev else 0,
                base_temp=(spec.temperature if spec.temperature is not None else 0.2),
                is_patch=is_patch,
                last_compiled=last_compiled,
            )
            if spec.temperature is not None:
                spec = dataclasses.replace(spec, temperature=plan["temperature"])
            if plan["restore_best"] and best_prev:
                for rel, text in best_prev["files"].items():
                    self.project.write(rel, text)
            elif plan["mode"] == "clean_slate" and attempts >= 2:
                self.project.revert(owned)
            # On retry >= 2 with a running best_draft (`passed > 0`), allow surgical
            # SEARCH/REPLACE patching when `auto_patch_min_bytes > 0` instead of
            # rewriting a multi-hundred-line module from scratch.
            prev_patch_override = getattr(self.project, "_retry_patch_module", None)
            if attempts >= 2 and has_passing_draft and getattr(self.project, "auto_patch_min_bytes", 0) > 0:
                self.project._retry_patch_module = chunk.module  # type: ignore[attr-defined]
                # Surgical patch of best_draft: deterministic, not a high-temp rewrite.
                spec = dataclasses.replace(spec, temperature=min(float(
                    spec.temperature if spec.temperature is not None else 0.2), 0.2))
            else:
                self.project._retry_patch_module = None  # type: ignore[attr-defined]
            swap_s = await self._ensure_model("build", "review")
            self._enter("build", spec.model, chunk, attempt=attempts)
            try:
                b = await self._stage_call(
                    run_id, chunk, "build",
                    stages.run_build, spec, self.status.goal, chunk, self.project,
                    research, failure, diagnosis, self.log_dir, contract, history,
                    **self._backend_kwargs(),
                )
            finally:
                self.project._retry_patch_module = prev_patch_override  # type: ignore[attr-defined]
            self._record(run_id, chunk, b, swap_s)
            chunk.attempts = attempts
            self.store.update_chunk(chunk.id, attempts=attempts)

            if not b.ok:
                if active_val_failure and not b.detail.startswith(stages.NO_SECTIONS):
                    failure = (
                        f"{b.detail}\n\n"
                        f"ACTIVE VALIDATION FAILURE STILL UNRESOLVED:\n{active_val_failure}"
                    )
                    diagnosis = active_val_diagnosis
                else:
                    failure, diagnosis = b.detail, ""
                self.store.update_chunk(chunk.id, last_error=b.detail[:4000])
                continue

            # --- did the rebuild actually change anything? ----------------
            # Run 3's chunk 1 emitted byte-identical files on all three attempts
            # while the prompt grew from 638 to 1393 tokens of feedback. Reviewing
            # the same bytes again cannot produce a different diagnosis, and two
            # further attempts cannot produce a different file.
            # `b.files` empty means there is nothing to compare, not that nothing
            # changed -- never read that as stagnation.
            owned = sorted(set(b.files) | set(self.project.chunk_files(chunk.module)))
            fingerprint = self._fingerprint(b.files) if b.files else ""
            # An identical rebuild is defiance only if the feedback was ACTIONABLE.
            # Run 10 handed the builder "swap.py:22 calls itself 'placeholder'" while
            # BUILD_PROMPT's output format allows it exactly two files, neither of
            # them swap.py. Re-emitting its own correct module was the only thing it
            # could do, and it was blocked for it. Feedback naming no file the chunk
            # owns is the loop's bug, not the model's.
            unactionable = stages.is_unactionable(failure, owned)
            if fingerprint and fingerprint == last_fingerprint and not unactionable \
                    and self.roster.block_on_identical_rebuild:
                self.emit(
                    "stagnant", chunk=chunk.idx, attempt=attempts,
                    detail="rebuild was byte-identical to the previous attempt",
                )
                # "Not responding to feedback" presumes feedback was given. When
                # review was skipped as self-explanatory, it was not: the builder
                # got raw pytest text and nothing else. Runs 11-13 all ended here,
                # and run 13 proves the message being exact is not enough -- the
                # gate said `add "from router import get_pancake_router_address"`
                # and the coder re-emitted the same file anyway.
                #
                # So spend the diagnosis before giving up, once. This is the whole
                # point of having a reasoning model in the roster, and it is the
                # cheapest remaining lever: one review against a wasted chunk.
                if not diagnosis and last_validate is not None and not escalated:
                    escalated = True
                    self.emit(
                        "escalated", chunk=chunk.idx, attempt=attempts,
                        detail="rebuilt identically having never been given a "
                               "diagnosis -- asking the reviewer before blocking",
                    )
                    if not await self._gate():
                        return "stopped"
                    diagnosis = await self._review(
                        run_id, chunk, last_validate, attempts, contract,
                        history=history,
                    )
                    if diagnosis.strip():
                        active_val_diagnosis = diagnosis
                        history.append(diagnosis.strip())
                        self._note_draft_review(chunk, diagnosis)
                    last_fingerprint = fingerprint
                    continue
                return self._block_chunk(
                    run_id, chunk, attempts, failure,
                    "build returned byte-identical files after being given the "
                    "diagnosis, so it is not responding to feedback",
                )
            last_fingerprint = fingerprint

            # --- validate (no model, no swap) ----------------------------
            if not await self._gate():
                return "stopped"
            self._enter("validate", "", chunk, attempt=attempts)
            v = await self._validate(run_id, chunk, owned, contract)
            last_validate = v

            # --- SEAL FIRST -----------------------------------------------
            # The gate has spoken: the chunk's own tests passed on this machine, and
            # that verdict is final. Nothing optional may run before it is recorded.
            #
            # Run 4, 18:58:49: chunk 3 validated green with 4 passing tests, then the
            # OPTIONAL post-pass audit hit its 240s cap, local_llm exited 1, and the
            # LocalLLMError unwound the whole loop. The run was marked `failed`, the
            # chunk was left `active` and never sealed, and chunk 4 never started.
            # Real work was destroyed by an audit that exists only to produce
            # commentary. Sealing before the audit makes that structurally impossible.
            if v.ok:
                self.store.seal_chunk(chunk.id)
                if self.project is not None and chunk.module:
                    # Remember the verified bytes so a later chunk that blocks on
                    # a shared file falls back to THIS state, not the pre-run one.
                    self.project.mark_sealed(self.project.chunk_files(chunk.module))
                self.store.set_call_outcome(chunk.id, "sealed")
                self.store.log(
                    run_id, "chunk", "sealed", chunk_id=chunk.id,
                    detail=f"{attempts} attempt(s)\n{v.detail[:2000]}",
                )

            # --- review --------------------------------------------------
            # After a failure the diagnosis is what the next build reads -- unless
            # the failure already names its own cause, in which case a 14B reasoning
            # model buys a restatement for 60-160s. After a pass it is an audit, and
            # roster.review_on_pass decides whether that is worth ~200s plus two swaps.
            review_text = ""
            skip_reason = ""
            if v.ok and not self.roster.review_on_pass:
                skip_reason = "review_on_pass=false: chunk passed, audit skipped"
            elif not v.ok and not self.roster.review_self_explanatory \
                    and stages.is_self_explanatory(v.detail):
                skip_reason = (
                    "failure names its own cause; the raw output goes straight to "
                    "the next build instead of a reasoning model"
                )

            # The contract rules behind a failing test, verbatim. Six t09
            # reviews quoted pytest's diff and never the R3 sentence the model
            # kept misreading; the reviewer and the next build both get it.
            rules_text = "" if v.ok else progress.rules_for_failure(
                v.detail, getattr(self.project, "references", None) or (),
                profile_name=self.project.profile.name,
            )

            focus = ({"summary": "", "actionable": False} if v.ok else
                     fault_localize.extract_failure_focus(
                         v.detail, self.project.profile.name))
            # Skip the LLM review on the FIRST actionable assertion failure (attempt 1)
            # so a trivial typo heals fast; on attempt 2+ run `review` (bounded-think
            # `chunkdiag` on Flint) so subtle contract/edge-case bugs get a real diagnosis!
            if (focus["actionable"] and not v.ok and not skip_reason
                    and not self.roster.review_self_explanatory and attempts == 1):
                skip_reason = ("deterministic fault localization extracted "
                               "exact failing assertions")

            if not skip_reason:
                if not await self._gate():
                    return "sealed" if v.ok else "stopped"
                v_review = (dataclasses.replace(v, detail=f"{rules_text}\n\n{v.detail}")
                            if rules_text else v)
                review_text = await self._review(run_id, chunk, v_review, attempts,
                                                 contract, history=history)
            else:
                self.store.log(
                    run_id, "review", "skipped", chunk_id=chunk.id, detail=skip_reason,
                )
                self.emit("stage_skipped", stage="review", chunk=chunk.idx,
                          detail=skip_reason)

            if v.ok:
                # Stamp again: the seal above happens before the audit, so any call
                # logged in between (the audit's own) would otherwise carry a blank
                # outcome and drop out of `--calls --outcome sealed`. Idempotent.
                self.store.set_call_outcome(chunk.id, "sealed")
                self.emit(
                    "chunk_sealed", idx=chunk.idx, name=chunk.name,
                    attempts=attempts, detail=v.detail[:600], review=review_text[:600],
                )
                return "sealed"

            # A review that declares the chunk impossible is a verdict only in native
            # standalone mode (`allow_globs` empty) when `allow_infeasible_verdict` is
            # enabled. In an in-repo Kanban card (`allow_globs` set), a human/planner
            # already approved the card, and bounded-think reviewers sometimes prefix
            # normal missing-code critiques with "INFEASIBLE:" (killing 4/12 Gate 1
            # cards mid-convergence on 2026-12-17). Treat it as advice there.
            is_inrepo_jail = bool(getattr(self.project, "allow_globs", ()))
            if (review_text.strip().upper().startswith("INFEASIBLE")
                    and not is_inrepo_jail
                    and getattr(self.roster, "allow_infeasible_verdict", True)):
                return self._block_chunk(
                    run_id, chunk, attempts, failure or v.detail,
                    f"review judged the chunk infeasible under the contract: "
                    f"{review_text.strip()[:300]}",
                )

            score = progress.parse_score(v.detail, self.project.profile.name)
            self._note_best_draft(chunk, score, list(b.files), attempts, review_text)

            # The raw validate text stays the chunk's `last_error`: the kanban
            # worker condenses its first line into the root cause, and a rules
            # header there would push the real error out.
            failure = "\n\n".join(
                x for x in (rules_text, focus["summary"], v.detail) if x)
            diagnosis = review_text
            active_val_failure = failure
            active_val_diagnosis = diagnosis
            if review_text.strip():
                history.append(review_text.strip())
            self.store.update_chunk(chunk.id, last_error=v.detail[:4000])

            # --- is this chunk still converging? ---------------------------
            # Include the localized failure locations/assertions alongside test ids
            # so a multi-assertion test advancing from line 19 -> 21 -> 28 (`t76`)
            # is recognized as forward progress rather than killed as stuck!
            stuck_after = int(getattr(self.roster, "stuck_after_builds", 0) or 0)
            stuck_sig = (
                tuple(score.failing)
                + tuple(focus.get("locations") or ())
                + tuple((focus.get("assertions") or ())[:2])
            ) if score.failing else ()
            if stuck_sig and stuck_sig == last_failing:
                stuck_streak += 1
            else:
                stuck_streak = 1 if stuck_sig else 0
            last_failing = stuck_sig
            if stuck_after and stuck_streak >= stuck_after:
                self.emit("stuck", chunk=chunk.idx, attempt=attempts,
                          failing=list(score.failing), builds=stuck_streak)
                return self._block_chunk(
                    run_id, chunk, attempts, v.detail,
                    f"the same failing test(s) ({', '.join(score.failing)[:300]}) "
                    f"for {stuck_streak} builds in a row; the chunk is not "
                    f"converging",
                )

    # -- bookkeeping -------------------------------------------------------

    def _enter(self, stage: str, model: str, chunk: Chunk, attempt: int = 0) -> None:
        self.status.stage = stage
        self.status.model = model or "-"
        self.status.attempt = attempt
        self.emit(
            "stage_start", stage=stage, model=model or "-",
            chunk=chunk.idx, name=chunk.name, attempt=attempt,
        )

    def _record(self, run_id: int, chunk: Chunk, r: stages.StageResult, swap_s: float) -> None:
        self.store.log(
            run_id, r.stage, "ok" if r.ok else "fail", chunk_id=chunk.id,
            model=r.model, seconds=r.seconds, swap_s=swap_s, detail=r.detail,
        )
        self._record_call(run_id, r, chunk_id=chunk.id, attempt=chunk.attempts)
        self.emit(
            "stage_end", stage=r.stage, ok=r.ok, seconds=r.seconds,
            swap_s=swap_s, model=r.model, detail=r.detail, chunk=chunk.idx,
        )

    def _record_call(
        self, run_id: int, r: stages.StageResult,
        chunk_id: int | None = None, attempt: int = 0,
    ) -> None:
        """Persist the prompt and the answer verbatim, with their token economics.

        Deterministic stages have no prompt, so there is nothing to store. Everything
        else is kept whole: this table exists to be read when a stage is behaving
        badly, and a truncated prompt is exactly the one you cannot diagnose from.
        """
        if not r.prompt:
            return
        raw = r.raw
        self.store.log_call(
            run_id, r.stage, prompt=r.prompt,
            output=(raw.text if raw else ""), chunk_id=chunk_id, attempt=attempt,
            role=(raw.role if raw else ""), model=r.model, seconds=r.seconds,
            prompt_tokens=(raw.prompt_tokens if raw else 0),
            output_tokens=(raw.output_tokens if raw else 0),
            reasoning_tokens=(raw.reasoning_tokens if raw else 0),
            no_content=(raw.no_content if raw else False),
            ok=r.ok,
        )
        if raw is not None and raw.hit_ceiling:
            # The runaway signature: the whole allowance went to thinking and no
            # answer was produced. Surfaced immediately because it is otherwise
            # indistinguishable from "the model was just slow".
            self.emit(
                "runaway", stage=r.stage, model=r.model, seconds=r.seconds,
                reasoning=raw.reasoning_tokens, output=raw.output_tokens,
            )

    # -- teardown ----------------------------------------------------------

    def shutdown(self, free_vram: bool = True) -> None:
        self.stop()
        if free_vram:
            try:
                self.modelctl.unload_all()
            except Exception:
                pass
        self.store.close()
