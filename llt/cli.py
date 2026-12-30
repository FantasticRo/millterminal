#!/usr/bin/env python3
"""The ``millterminal`` command (also ``python -m llt``).

Also supports a headless run for scripting and for the scheduled case, where a
full-screen TUI is useless:

    millterminal --headless "build a fee calculator"

Subcommands (``millterminal doctor``, ``millterminal run-json``) dispatch to
their own modules; with none given, the options below apply.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from .config import Roster
from .engine import Engine
from .stages import InfeasibleGoal


async def _headless(goal: str, roster: Roster) -> int:
    engine = Engine(roster=roster)

    def show(ev: dict) -> None:
        kind = ev.get("kind")
        # ASCII only: this stream lands in a cp1252 console on Windows.
        if kind == "stage_start":
            print(f"  {ev['stage']:<9} {ev.get('model','-'):<30} ...", flush=True)
        elif kind == "stage_end":
            print(f"  {'ok ' if ev['ok'] else 'FAIL'} {ev['stage']} {ev.get('seconds',0):.1f}s", flush=True)
            if not ev["ok"]:
                for line in str(ev.get("detail", "")).splitlines()[:10]:
                    print(f"       {line}", flush=True)
        elif kind == "swap":
            print(f"  swap      {ev['detail']}", flush=True)
        elif kind == "chunk_start":
            print(f"\n── chunk {ev['idx']}: {ev['name']} ({ev['module']})", flush=True)
        elif kind == "chunk_sealed":
            print(f"  SEALED after {ev['attempts']} attempt(s)", flush=True)
        elif kind == "chunk_blocked":
            print(f"  BLOCKED after {ev['attempts']} attempts", flush=True)
            if ev.get("reason"):
                print(f"       {str(ev['reason'])[:200]}", flush=True)
        elif kind == "stale_source":
            print(f"\n!! STALE PROCESS: {ev.get('detail','')}\n", flush=True)
        elif kind == "stage_error":
            print(f"  {ev['stage']} FAILED: {str(ev.get('detail',''))[:200]}", flush=True)
        elif kind == "stagnant":
            print(
                f"  STAGNANT attempt {ev['attempt']} rebuilt byte-identical files",
                flush=True,
            )
        elif kind == "preflight":
            print(f"\npreflight: {ev.get('detail','')}\n", flush=True)
        elif kind == "debris":
            print(
                f"  debris    chunk {ev['chunk']} is not to blame - "
                f"{', '.join(ev.get('files', []))} came from an earlier run; "
                f"quarantined {ev.get('quarantined', [])}, re-validating",
                flush=True,
            )
        elif kind == "plan_redacted":
            print("\n!! PLAN CONSTANTS REMOVED (the gate would refuse them in code):", flush=True)
            for item in ev.get("items", []):
                print(f"     {item}", flush=True)
            print(flush=True)
        elif kind == "reconciled":
            print(
                f"  reconciled a chunk left in flight; quarantined "
                f"{ev.get('quarantined', [])}",
                flush=True,
            )
        elif kind == "stage_skipped":
            print(f"  skipped {ev['stage']}: {ev.get('detail','')}", flush=True)
        elif kind == "infeasible":
            print(f"\nINFEASIBLE GOAL: {ev.get('detail','')}", flush=True)
            print(
                "  Nothing was built. Restate the goal, or widen contract.allow_imports"
                " / allow_network in roster.json.",
                flush=True,
            )
        elif kind == "halted":
            print(f"\nHALTED: {ev.get('reason','')}", flush=True)
        elif kind == "planned":
            print(f"plan: {len(ev['chunks'])} chunks", flush=True)
            for c in ev["chunks"]:
                print(f"  {c['idx']}. {c['name']}  [{c['module']}]", flush=True)
        elif kind == "run_end":
            # A run that sealed nothing is a failed run, and must not print "done".
            verdict = "FAILED" if ev.get("status") == "failed" else "done"
            print(
                f"\n{verdict}: {ev['sealed']} sealed / {ev['blocked']} blocked of {ev['total']}; "
                f"{ev['model_seconds']:.0f}s model, {ev['swap_seconds']:.0f}s swapping",
                flush=True,
            )

    engine.subscribe(show)
    try:
        try:
            await engine.start(goal)
        except InfeasibleGoal:
            # Already reported through the `infeasible` event above. A verdict, not
            # a crash: exit 3 so a caller can tell "the goal is wrong for this
            # contract" from "the loop broke" (2) and "chunks blocked" (1).
            return 3
        await engine.start_loop()
        prog = engine.store.progress(engine.status.run_id or 0)
        return 0 if prog["blocked"] == 0 else 1
    finally:
        engine.shutdown()


def find_interpreter_with(module: str) -> Path | None:
    """Look for a nearby interpreter that already has `module` installed.

    Checks project venvs before falling back to a scan, because the answer is
    almost always "the venv sitting next to the repo".
    """
    here = Path(__file__).resolve().parent.parent
    candidates = [
        here / ".venv" / "Scripts" / "python.exe",
        here.parent / ".venv" / "Scripts" / "python.exe",
        here / ".venv" / "bin" / "python",
        here.parent / ".venv" / "bin" / "python",
    ]
    import subprocess as _sp
    for c in candidates:
        if not c.is_file() or c.resolve() == Path(sys.executable).resolve():
            continue
        try:
            r = _sp.run([str(c), "-c", f"import {module}"], capture_output=True, timeout=30)
            if r.returncode == 0:
                return c
        except (OSError, _sp.TimeoutExpired):
            continue
    return None


def _explain_missing_ui_dep(exc: ImportError) -> int:
    """Turn a bare ModuleNotFoundError into an actionable message.

    This exists because of a real incident: `textual` was installed into the repo's
    .venv, but a fresh PowerShell resolves `python` to a different interpreter that
    happens to sit earlier on PATH. The user got a raw traceback whose one useful
    line ("No module named 'textual'") did not say *which* Python was looking, nor
    that a working interpreter was sitting right there. On Windows especially,
    "python" is rarely the Python you think it is, so the failure names both.
    """
    missing = getattr(exc, "name", None) or "textual"
    lines = [
        "",
        f"MillTerminal cannot start: the '{missing}' package is not installed",
        "for the Python that is running it.",
        "",
        f"  running:  {sys.executable}",
    ]
    found = find_interpreter_with(missing)
    if found:
        lines += [
            f"  has it:   {found}",
            "",
            "Use that interpreter instead:",
            "",
            f"    & '{found}' -m llt",
            "",
            "or activate it for the whole session:",
            "",
            f"    & '{found.parent / 'Activate.ps1'}'",
            "    millterminal",
        ]
    else:
        lines += [
            "",
            "Install the dependencies for this interpreter:",
            "",
            f"    & '{sys.executable}' -m pip install \"millterminal[tui]\"",
        ]
    lines += [
        "",
        "The loop itself needs no UI package -- this runs on any interpreter:",
        "",
        "    millterminal --headless \"your goal\"",
        "",
    ]
    sys.stderr.write("\n".join(lines) + "\n")
    return 2


def _measure_vram(roster: Roster, roster_path: Path | None, write: bool) -> int:
    """Re-measure every roster model with `lms load --estimate-only`.

    The VRAM table decides whether a stage handoff costs a 40-second model load, so
    it is measured rather than reasoned about. Hand-arithmetic got the coder+gemma
    pair wrong by enough to flip that decision.
    """
    import json as _json
    import re as _re
    import shutil as _shutil
    import subprocess as _subprocess

    lms = _shutil.which("lms")
    if not lms:
        print("lms CLI not found; cannot measure.", file=sys.stderr)
        return 2

    measured: dict[str, int] = {}
    for model in sorted(set(roster.weights_mib) | set(roster.distinct_models())):
        proc = _subprocess.run(
            [lms, "load", model, "-c", "8192", "--estimate-only", "-y"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        m = _re.search(r"Estimated GPU Memory:\s*([\d.]+)\s*(GiB|MiB)", out)
        if not m:
            print(f"  {model:<32} no estimate (skipped)")
            continue
        mib = int(round(float(m.group(1)) * (1024 if m.group(2) == "GiB" else 1)))
        measured[model] = mib
        old = roster.weights_mib.get(model)
        delta = f"  (was {old})" if old is not None and old != mib else ""
        print(f"  {model:<32} {mib:>6} MiB{delta}")

    budget = roster.budget_mib
    # ASCII only: this prints to a cp1252 console on Windows.
    print(f"\nbudget {budget} MiB - pairs that fit together:")
    names = sorted(measured)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if measured[a] + measured[b] <= budget:
                print(f"  {a} + {b} = {measured[a] + measured[b]} MiB")
    if roster.exclusive_residency:
        # Otherwise this listing reads as a plan. It is not: exclusive residency
        # keeps ONE model on the card whatever the pairs say. It stays printed
        # because it is the evidence for whether that rule still costs nothing.
        print("  (informational: exclusive_residency keeps one model resident,")
        print("   so no pair is ever loaded together - see roster.json _vram_comment)")

    if write and measured:
        data = _json.loads(roster_path.read_text(encoding="utf-8"))
        data["vram"]["weights_mib"].update(measured)
        data["vram"]["kv_overhead_mib"] = 0
        roster_path.write_text(_json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"\nwrote {len(measured)} measurements to {roster_path}")
    return 0



def _inspect(args) -> int:
    """Read side of the prompt log: --last, --calls, --prompts."""
    from .inspect import format_call, format_call_list, format_stage_stats
    from .state import Store

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    store = Store()
    try:
        if args.prompts:
            print(format_stage_stats(store, args.run))
            return 0

        if args.calls is not None:
            rows = store.calls(stage=args.calls or None, run_id=args.run,
                               outcome=args.outcome, limit=40)
            print(format_call_list(rows))
            return 0

        row = store.last_call(stage=args.last or None, run_id=args.run)
        if row is None:
            where = f" for stage {args.last!r}" if args.last else ""
            print(f"no calls logged{where} yet -- run a goal first", file=sys.stderr)
            return 1
        print(format_call(row, full=args.full))
        return 0
    finally:
        store.close()


def _check_workspace(roster, name: str, sweep: bool) -> int:
    """Report what a project's workspace would hand the next run that uses it.

    Run 10 halted with 0 sealed because `workspace/<project>/swap.py` -- left by a
    run that died mid-chunk months of debugging earlier in the same evening -- made
    every chunk fail on a file none of them wrote. The loop now sweeps this at
    startup, but the question "what is in there?" is worth being able to ask
    without starting a run.
    """
    from llt.config import WORKSPACE
    from llt.sandbox import Project
    from llt.stages import all_findings, run_preflight

    roots = [Path(WORKSPACE) / name] if name else sorted(
        p for p in Path(WORKSPACE).glob("*") if p.is_dir()
    )
    if not roots:
        print(f"no projects under {WORKSPACE}")
        return 0

    dirty = 0
    for root in roots:
        if not root.exists():
            print(f"no such project: {root}")
            return 1
        proj = Project(root.name)
        findings = all_findings(proj, roster.contract)
        print(f"\n{root.name}  [contract {roster.contract.name}]")
        if not findings:
            print("  clean")
            continue
        dirty += 1
        for f in findings:
            print(f"  {f}")
        if sweep:
            pre = run_preflight(proj, roster.contract)
            print(f"  -> {pre.summary()}")
        else:
            print("  -> re-run with --sweep to quarantine these into _blocked/")
    if dirty and not sweep:
        print("\nA run starting in a dirty workspace sweeps it automatically.")
    return 0


def _check_contract(roster) -> int:
    """Print the active contract so its facts get looked at BEFORE a live run.

    For a DeFi toolkit a wrong address is worse than a missing one -- it passes
    tests and reaches production. The facts block is the one place a human can
    catch that, and it is worth making easy to read.
    """
    import importlib.util as _u

    c = roster.contract
    print(f"contract profile : {c.name}")
    if roster.contract_profiles:
        print(f"available        : {', '.join(roster.contract_profiles)}")
    print(f"allow_imports    : {', '.join(sorted(c.allow_imports)) or '(stdlib only)'}")
    if c.allow_network:
        where = ", ".join(c.network_allowlist) if c.network_allowlist else "ANY HOST"
        print(f"network          : ALLOWED -> {where}")
    else:
        print("network          : blocked")
    print(f"min_assertions   : {c.min_assertions}")
    print(f"addresses must be known: {c.require_known_addresses}")

    missing = sorted(m for m in c.allow_imports if not _u.find_spec(m))
    if missing:
        print(f"\n!! NOT INSTALLED: {', '.join(missing)}")
        print("   The gate would allow these imports but the tests would fail on them.")
        print(f"   Interpreter: {sys.executable}")

    if c.reference_facts:
        print(f"\nreference facts ({len(c.reference_facts)}), injected into research and build:")
        for f in c.reference_facts:
            print(f"  - {f}")
    if c.known_addresses:
        print(f"\n{len(c.known_addresses)} address(es) treated as verified:")
        for a in sorted(c.known_addresses):
            print(f"  {a}")
        print("\n  CHECK THESE AGAINST BSCSCAN BEFORE A LIVE RUN. A wrong address is")
        print("  worse than a missing one: it passes tests and reaches production.")
    return 0


_SUBCOMMANDS = {
    "doctor": ("llt.doctor", "main"),
    "run-json": ("llt.run_json", "main"),
}


def _dispatch(name: str, rest: list[str]) -> int:
    """Run a subcommand from its own module, so ``--help`` never imports them."""
    import importlib

    modname, func = _SUBCOMMANDS[name]
    try:
        mod = importlib.import_module(modname)
    except ModuleNotFoundError as exc:
        if exc.name != modname:
            raise
        sys.stderr.write(f"millterminal {name}: not available in this build\n")
        return 2
    return int(getattr(mod, func)(rest) or 0)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in _SUBCOMMANDS:
        return _dispatch(argv[0], argv[1:])
    ap = argparse.ArgumentParser(prog="millterminal", description="MillTerminal")
    ap.add_argument("--headless", metavar="GOAL", help="plan and build a goal without the TUI")
    ap.add_argument("--roster", help="path to a roster.json")
    ap.add_argument("--policy", choices=["best_per_stage", "resident_pair"],
                    help="override the roster's model policy for this run")
    ap.add_argument("--measure-vram", action="store_true",
                    help="re-measure each model's VRAM at 8192 ctx via lms --estimate-only")
    ap.add_argument("--write", action="store_true",
                    help="with --measure-vram, write the measurements back into roster.json")
    ap.add_argument("--last", nargs="?", const="", metavar="STAGE",
                    help="print the last prompt+result, optionally for one stage "
                         "(plan/research/build/review)")
    ap.add_argument("--full", action="store_true",
                    help="with --last, print the prompt and output untruncated")
    ap.add_argument("--calls", nargs="?", const="", metavar="STAGE",
                    help="list recent calls, optionally filtered to one stage")
    ap.add_argument("--outcome", metavar="SEALED|BLOCKED",
                    help="with --calls, keep only calls whose chunk ended that way")
    ap.add_argument("--prompts", action="store_true",
                    help="per-stage timing, prompt size and thinking share -- the tuning table")
    ap.add_argument("--run", type=int, help="restrict --prompts/--calls to one run id")
    ap.add_argument("--contract", metavar="NAME",
                    help="contract profile to run under (default: roster's contract_profile)")
    ap.add_argument("--check-contract", action="store_true",
                    help="print the active contract and its verified facts, then exit")
    ap.add_argument("--force", action="store_true",
                    help="ignore an 'infeasible' verdict and plan the goal anyway")
    ap.add_argument("--check-workspace", nargs="?", const="", metavar="PROJECT",
                    help="report debris a previous run left in a sandbox (all projects "
                         "if no name given), then exit")
    ap.add_argument("--sweep", action="store_true",
                    help="with --check-workspace: quarantine what it finds into _blocked/")
    ap.epilog = "subcommands: " + ", ".join(sorted(_SUBCOMMANDS))
    args = ap.parse_args(argv)

    if args.prompts or args.last is not None or args.calls is not None:
        return _inspect(args)


    roster_path = Path(args.roster) if args.roster else None
    roster = Roster.load(roster_path)

    if args.measure_vram:
        if args.write and roster_path is None:
            sys.stderr.write("--write needs an explicit --roster path\n")
            return 2
        return _measure_vram(roster, roster_path, args.write)

    if args.contract:
        roster = Roster(dict(roster._data, contract_profile=args.contract))

    if args.force:
        roster = Roster(dict(roster._data, allow_infeasible_verdict=False))

    if args.check_contract:
        return _check_contract(roster)

    if args.check_workspace is not None:
        return _check_workspace(roster, args.check_workspace, args.sweep)

    if args.policy and args.policy != roster.policy:
        data = dict(roster._data, policy=args.policy)
        roster = Roster(data)

    if args.headless:
        return asyncio.run(_headless(args.headless, roster))

    try:
        from .tui import LoopApp
    except ImportError as e:
        return _explain_missing_ui_dep(e)

    LoopApp(roster=roster).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
