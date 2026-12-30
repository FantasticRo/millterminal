#!/usr/bin/env python3
"""The terminal interface.

Textual rather than a prompt/response REPL for one reason: a stage can take 40
seconds and a chunk several minutes, and an interface you cannot type into while
that happens is an interface you end up ctrl-C-ing. Here the loop runs as a
background task, the log streams, and the input line stays live -- `pause`, `why 3`
and `roster` all work mid-build.

Every number the sidebar shows comes from the store or from `lms ps`; nothing here
estimates. In particular the swap counter is real measured seconds, because under
the best_per_stage roster that is the number worth watching.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Footer, Header, Input, RichLog, Static

from .config import Roster, STAGES
from .engine import Engine
from .sandbox import SandboxViolation
from .stages import InfeasibleGoal
from .state import Store

SIDEBAR_W = 42   # must match `#side { width: }` in CSS below
LABEL_W = 11     # the full label prefix, e.g. len("  project  ") -- two leading
                 # spaces plus a nine-wide name. Getting this wrong by two was
                 # enough to soft-wrap the goal mid-word.

STAGE_COLOUR = {
    "plan": "magenta",
    "research": "cyan",
    "build": "yellow",
    "validate": "bold white",
    "review": "blue",
}

HELP = """[b]commands[/b]
  [cyan]goal[/] <text>     plan a new goal into chunks (does not start building)
  [cyan]run[/]             start / resume the build loop
  [cyan]pause[/]           finish the current stage, then hold
  [cyan]stop[/]            stop the loop after the current stage
  [cyan]status[/]          run state, progress, timing
  [cyan]chunks[/]          the plan and each chunk's status
  [cyan]why[/] <n>         chunk n in full: spec, last error, review
  [cyan]files[/]           what has been written to the sandbox
  [cyan]last[/] [stage]     the last prompt + result (add [cyan]full[/] for untruncated)
  [cyan]calls[/] [stage]    recent model calls with cost and outcome
  [cyan]prompts[/]          per-stage timing, prompt size, thinking share
  [cyan]roster[/]          stage -> model map and what swapping costs
  [cyan]contract[/] [name]  what generated code may do; switch profile (strict / defi_live)
  [cyan]vram[/]            what is resident on the GPU right now
  [cyan]runs[/]            recent runs
  [cyan]attach[/] <id>     re-attach to an earlier run
  [cyan]reset[/] confirm   wipe the current project's sandbox
  [cyan]help[/]  [cyan]quit[/]
"""


class LoopApp(App):
    TITLE = "LocalMill"
    SUB_TITLE = "research -> build -> validate -> review, on local models"

    CSS = """
    Screen { layout: vertical; }
    #body { height: 1fr; }
    #log {
        width: 3fr; border: round $primary; padding: 0 1;
        background: $surface;
    }
    #side { width: 42; border: round $accent; padding: 0 1; }  /* == SIDEBAR_W */
    #side Static { height: auto; }
    #prompt { dock: bottom; }
    .dim { color: $text-muted; }
    """

    # f2, not ctrl+p: Textual reserves ctrl+p for its command palette, which silently
    # shadowed this binding -- the footer rendered "^p palette" and pause never fired.
    # Caught by looking at an actual screenshot; no headless assertion would have
    # noticed, which is why test_no_binding_collides_with_a_reserved_key now exists.
    BINDINGS = [
        Binding("f2", "toggle_pause", "pause/resume", show=True),
        Binding("f3", "show_status", "status", show=True),
        Binding("ctrl+c", "quit", "quit", show=True, priority=True),
    ]

    def __init__(self, roster: Roster | None = None):
        super().__init__()
        self.roster = roster or Roster.load()
        self.engine = Engine(roster=self.roster)
        self.engine.subscribe(self._on_event)

    # -- layout ------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body"):
            yield RichLog(id="log", markup=True, wrap=True, highlight=False)
            with Vertical(id="side"):
                yield Static("", id="sidebar")
        yield Input(placeholder="goal <what to build>   |   help", id="prompt")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#prompt", Input).focus()
        log = self.query_one("#log", RichLog)
        log.write("[b]LocalMill[/b]")
        c = self.roster.contract
        # Kept to one line on purpose: the full allowlist wrapped to three and buried
        # the one word that matters. `contract` prints the detail on demand.
        if not c.allow_network:
            net = "no network"
        elif c.network_allowlist:
            net = f"{len(c.network_allowlist)} host(s)"
        else:
            net = "[red]ANY HOST[/red]"
        pkgs = f"+{len(c.allow_imports)} pkg(s)" if c.allow_imports else "stdlib only"
        log.write(
            f"policy [b]{self.roster.policy}[/b]   "
            f"contract [b]{c.name}[/b] [dim]({pkgs}, {net})[/dim]"
        )
        self._write_swap_warning()
        log.write(
            "type [cyan]help[/] for commands, [cyan]contract[/] for what code may do, "
            "or [cyan]goal <what to build>[/] to begin.\n"
        )
        self._refresh_sidebar()
        self.set_interval(3.0, self._refresh_sidebar)

    def _write_swap_warning(self) -> None:
        """State the cost of the chosen policy up front rather than letting it show
        up as unexplained 40-second stalls."""
        log = self.query_one("#log", RichLog)
        plan = self.roster.swap_plan()
        swaps = [f"{a}->{b}" for a, b, costs in plan if costs]
        if swaps:
            log.write(
                f"[yellow]note[/] this roster swaps models at: {', '.join(swaps)} "
                f"— {len(swaps)} model load(s) per chunk. "
                f"Models: {', '.join(self.roster.distinct_models())}"
            )
            log.write(
                "[dim]any two of these exceed the card, so each handoff unloads before it loads. "
                "set \"policy\": \"resident_pair\" in roster.json to remove the swaps.[/dim]"
            )
        else:
            log.write("[green]note[/] all stage models fit in VRAM together — no swaps.")

    # -- engine events -----------------------------------------------------

    def _on_event(self, ev: dict) -> None:
        log = self.query_one("#log", RichLog)
        kind = ev.get("kind")

        if kind == "run_start":
            log.write(f"\n[b]goal[/b] {ev['goal']}")
            log.write(
                f"[dim]sandbox workspace/{ev['project']}/  policy {ev['policy']}  "
                f"contract [b]{self.roster.contract.name}[/b][/dim]"
            )

        elif kind == "planned":
            log.write(f"[b]plan[/b] — {len(ev['chunks'])} chunks")
            for c in ev["chunks"]:
                log.write(f"  [dim]{c['idx']}.[/dim] {c['name']}  [dim]{c['module']}[/dim]")
            log.write("[green]ready[/] — type [cyan]run[/] to build.\n")

        elif kind == "chunk_start":
            log.write(f"\n[b]── chunk {ev['idx']}[/b] {ev['name']}  [dim]{ev['module']}[/dim]")

        elif kind == "swap":
            if ev.get("error"):
                log.write(f"  [red]swap[/]      {ev['detail']}")
            else:
                log.write(f"  [dim]swap[/]      {ev['detail']}")

        elif kind == "stage_start":
            attempt = f" [dim](attempt {ev['attempt']})[/dim]" if ev.get("attempt", 0) > 1 else ""
            colour = STAGE_COLOUR.get(ev["stage"], "white")
            log.write(
                f"  [{colour}]{ev['stage']:<9}[/{colour}] {ev.get('model', '') or '-':<30}"
                f" [dim]running…[/dim]{attempt}"
            )

        elif kind == "stage_end":
            mark = "[green]ok[/]" if ev["ok"] else "[red]FAIL[/]"
            log.write(f"  [dim]└─[/dim] {mark} {ev['stage']} in {ev.get('seconds', 0):.1f}s")
            if not ev["ok"] or ev["stage"] in ("validate", "review"):
                for line in str(ev.get("detail", "")).strip().splitlines()[:12]:
                    log.write(f"     [dim]{_esc(line)}[/dim]")

        elif kind == "runaway":
            log.write(
                f"  [red b]runaway[/] {ev['stage']} spent its whole budget thinking "
                f"({ev['reasoning']}/{ev['output']} tokens) in {ev['seconds']:.0f}s and "
                f"returned nothing — [dim]last {ev['stage']}[/dim] to inspect"
            )

        elif kind == "chunk_sealed":
            log.write(
                f"  [green b]✓ sealed[/] chunk {ev['idx']} after {ev['attempts']} attempt(s)"
            )

        elif kind == "chunk_blocked":
            log.write(
                f"  [red b]✗ blocked[/] chunk {ev['idx']} after {ev['attempts']} attempts — "
                f"[dim]why {ev['idx']}[/dim] for the detail"
            )
            if ev.get("reason"):
                log.write(f"     [dim]{_esc(str(ev['reason'])[:160])}[/dim]")

        elif kind == "stale_source":
            log.write(
                f"[red b]!! STALE PROCESS[/] {_esc(str(ev.get('detail', '')))}\n"
                f"  [dim]quit (ctrl+c) and relaunch .\\llt.ps1[/dim]"
            )

        elif kind == "stage_error":
            log.write(
                f"  [red b]{ev['stage']} failed[/] {_esc(str(ev.get('detail', ''))[:200])}\n"
                f"     [dim]the loop carries on; this counts as a failed stage, "
                f"not a dead run[/dim]"
            )

        elif kind == "stagnant":
            log.write(
                f"  [yellow b]stagnant[/] chunk {ev['chunk']} attempt {ev['attempt']} "
                f"rebuilt byte-identical files — [dim]not responding to the diagnosis[/dim]"
            )

        elif kind == "stage_skipped":
            log.write(f"  [dim]skipped {ev['stage']} — {_esc(str(ev.get('detail', '')))}[/dim]")

        elif kind == "preflight":
            log.write(f"[yellow]preflight[/] {_esc(str(ev.get('detail', '')))}")
            if ev.get("kept"):
                log.write(
                    "  [red]a sealed chunk owns a file the gate now refuses[/] — "
                    "[dim]the contract moved under verified work; re-run in a fresh "
                    "project rather than sweeping it[/dim]"
                )

        elif kind == "debris":
            log.write(
                f"  [yellow b]debris[/] chunk {ev['chunk']} is not to blame — "
                f"[dim]{_esc(', '.join(ev.get('files', [])))} came from an earlier "
                f"run[/dim]"
            )
            log.write(
                f"     [dim]quarantined {_esc(str(ev.get('quarantined', [])))}; "
                f"re-validating, no attempt charged[/dim]"
            )

        elif kind == "plan_redacted":
            log.write(
                "[yellow b]plan constants removed[/] — [dim]the gate would refuse "
                "these in code, so a chunk asserting one could never pass[/dim]"
            )
            for item in ev.get("items", []):
                log.write(f"  [dim]{_esc(str(item))}[/dim]")

        elif kind == "reconciled":
            log.write(
                f"  [dim]reconciled a chunk left in flight by an earlier process; "
                f"quarantined {_esc(str(ev.get('quarantined', [])))}[/dim]"
            )

        elif kind == "infeasible":
            alts = ev.get("alternatives") or []
            log.write(
                f"[yellow b]infeasible under contract "
                f"'{_esc(str(ev.get('contract', '?')))}'[/] — "
                f"{_esc(str(ev.get('detail', '')))}"
            )
            log.write("  [dim]nothing was built.[/dim]")
            if alts:
                best = "defi_live" if "defi_live" in alts else alts[0]
                log.write(
                    f"  this roster also has: [b]{', '.join(alts)}[/b]\n"
                    f"  to allow chain access and eth_utils/eth_abi, type "
                    f"[cyan]contract {best}[/cyan] then run the goal again."
                )
            else:
                log.write(
                    "  [dim]restate the goal, or widen contract.allow_imports / "
                    "allow_network in roster.json.[/dim]"
                )

        elif kind == "halted":
            log.write(f"\n[red b]halted[/] {_esc(str(ev.get('reason', '')))}")

        elif kind == "run_end":
            verdict = "[red b]run FAILED[/]" if ev.get("status") == "failed" else "[b]run finished[/b]"
            log.write(
                f"\n{verdict} — {ev['sealed']} sealed, {ev['blocked']} blocked "
                f"of {ev['total']}; {ev['model_seconds']:.0f}s in models, "
                f"{ev['swap_seconds']:.0f}s swapping."
            )

        elif kind == "error":
            log.write(f"[red]error[/] {_esc(str(ev.get('detail')))}")

        self._refresh_sidebar()

    # -- sidebar -----------------------------------------------------------

    def _refresh_sidebar(self) -> None:
        self.query_one("#sidebar", Static).update(self._sidebar_text())

    def _sidebar_text(self) -> str:
        """Build the sidebar as markup. Pure and separate from the widget so its
        width discipline can be asserted -- a value wider than the panel soft-wraps
        mid-word and reads as a broken layout, not as a long goal."""
        st = self.engine.status
        # The sidebar is SIDEBAR_W wide less its border and padding; a label eats
        # LABEL_W more. Truncating any wider makes Static soft-wrap mid-word, which
        # reads as a broken layout rather than as a long goal.
        val_w = SIDEBAR_W - 4 - LABEL_W
        lines = ["[b]run[/b]"]
        lines.append(f"  state    [b]{st.state}[/b]")
        if st.goal:
            lines.append(f"  goal     {_wrap(st.goal, val_w)}")
            lines.append(f"  project  [dim]{_wrap(st.project, val_w)}[/dim]")

        if st.run_id:
            p = self.engine.store.progress(st.run_id)
            lines += [
                "",
                "[b]progress[/b]",
                f"  chunks   {p['sealed']}/{p['total']} sealed"
                + (f", [red]{p['blocked']} blocked[/red]" if p["blocked"] else ""),
                f"  model    {p['model_seconds']:.0f}s",
                f"  swapping [yellow]{p['swap_seconds']:.0f}s[/yellow]",
            ]
            if p["model_seconds"] + p["swap_seconds"] > 0:
                frac = p["swap_seconds"] / (p["model_seconds"] + p["swap_seconds"]) * 100
                lines.append(f"  [dim]{frac:.0f}% of wall time is model loading[/dim]")

        if st.stage:
            lines += ["", "[b]now[/b]", f"  chunk    {st.chunk_idx}/{st.chunk_total}"]
            if st.chunk_name:
                lines.append(f"  {_wrap(st.chunk_name, SIDEBAR_W - 6)}")
            colour = STAGE_COLOUR.get(st.stage, "white")
            lines.append(f"  stage    [{colour}]{st.stage}[/{colour}]")
            lines.append(f"  model    [dim]{_wrap(st.model, SIDEBAR_W - 4 - LABEL_W)}[/dim]")

        try:
            v = self.engine.modelctl.vram_report()
            lines += ["", "[b]gpu[/b]"]
            colour = "red" if v["over"] else "green"
            lines.append(f"  [{colour}]{v['used_mib']}[/{colour}] / {v['budget_mib']} MiB")
            for r in v["resident"] or ["(nothing resident)"]:
                lines.append(f"  [dim]{_wrap(r, SIDEBAR_W - 6)}[/dim]")
            if v.get("crowded"):
                # One model at a time is the rule; two means something outside the
                # loop loaded one, and the next stage will crawl on CPU layers.
                lines.append("  [red]2+ resident — expect CPU offload[/red]")
        except Exception:
            pass

        return "\n".join(lines)

    # -- input -------------------------------------------------------------

    @on(Input.Submitted, "#prompt")
    async def _submit(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        log = self.query_one("#log", RichLog)
        log.write(f"[b green]>[/b green] {_esc(text)}")
        try:
            await self._dispatch(text)
        except Exception as e:  # noqa: BLE001 - a bad command must not kill the app
            log.write(f"[red]error[/] {_esc(repr(e))}")
        self._refresh_sidebar()

    async def _dispatch(self, text: str) -> None:
        log = self.query_one("#log", RichLog)
        cmd, _, rest = text.partition(" ")
        cmd, rest = cmd.lower(), rest.strip()

        if cmd in ("quit", "exit", "q"):
            self.engine.shutdown()
            self.exit()

        elif cmd == "help":
            log.write(HELP)

        elif cmd in ("goal", "build"):
            if not rest:
                log.write("[red]usage[/] goal <what to build>")
                return
            if self.engine.busy:
                log.write("[red]busy[/] — pause and stop the current run first")
                return
            log.write("[dim]planning…[/dim]")
            self.run_worker(self._plan(rest), exclusive=False)

        elif cmd in ("run", "start", "resume", "go"):
            if self.engine.status.run_id is None:
                log.write("[red]no run[/] — set a goal first")
                return
            if self.engine.busy:
                self.engine.resume()
                log.write("[green]resumed[/]")
                return
            self.engine.start_loop()
            log.write("[green]building[/] — type [cyan]pause[/] to hold")

        elif cmd == "pause":
            self.engine.pause()
            log.write("[yellow]pausing[/] — will hold after the current stage")

        elif cmd == "stop":
            self.engine.stop()
            log.write("[yellow]stopping[/] after the current stage")

        elif cmd == "status":
            self._cmd_status()

        elif cmd == "chunks":
            self._cmd_chunks()

        elif cmd == "why":
            self._cmd_why(rest)

        elif cmd == "files":
            self._cmd_files()

        elif cmd == "last":
            self._cmd_last(rest)

        elif cmd == "calls":
            self._cmd_calls(rest)

        elif cmd == "prompts":
            self._cmd_prompts()

        elif cmd == "roster":
            self._cmd_roster()

        elif cmd == "vram":
            v = self.engine.modelctl.vram_report()
            log.write(f"resident: {', '.join(v['resident']) or '(none)'}")
            log.write(f"estimated {v['used_mib']} / {v['budget_mib']} MiB")
            if v.get("exclusive"):
                log.write("[dim]policy: one model resident at a time[/dim]")
                if v.get("crowded"):
                    log.write("[red]2+ models resident[/] — something outside the loop "
                              "loaded one; stages will spill to CPU")
            log.write(f"[dim]swap time so far: {self.engine.modelctl.total_swap_seconds():.0f}s[/dim]")

        elif cmd == "runs":
            for r in self.engine.store.runs(15):
                log.write(
                    f"  [dim]{r['id']:>3}[/dim] {r['status']:<9} {r['project']:<28} "
                    f"[dim]{_wrap(r['goal'], 60)}[/dim]"
                )

        elif cmd == "attach":
            self.engine.attach(int(rest))
            log.write(f"[green]attached[/] to run {rest}")
            self._cmd_chunks()

        elif cmd == "reset":
            if rest != "confirm":
                log.write("[red]reset[/] wipes this project's sandbox. type: [cyan]reset confirm[/]")
                return
            if self.engine.project is None:
                log.write("[red]no project[/]")
                return
            self.engine.project.reset()
            log.write(f"[yellow]wiped[/] {self.engine.project.root}")

        elif cmd == "contract":
            self._cmd_contract(rest.strip())

        elif cmd == "force":
            on = rest.strip().lower() not in ("off", "0", "false")
            self.roster = Roster({**self.roster._data,
                                  "allow_infeasible_verdict": not on})
            self.engine.roster = self.roster
            if on:
                log.write(
                    "[yellow b]force on[/] — an 'infeasible' verdict will be ignored "
                    "and the goal planned anyway.\n"
                    "  [dim]the contract's gates still apply; only the planner's "
                    "refusal is overridden. [cyan]force off[/cyan] to restore.[/dim]"
                )
            else:
                log.write("[green]force off[/] — the planner may refuse a goal again.")

        else:
            log.write(f"[red]unknown command[/] {_esc(cmd)} — try [cyan]help[/]")

    def _cmd_contract(self, name: str) -> None:
        """Show or switch the contract profile.

        Exists because run 5 hit a wall that was one word wide: the planner refused
        a BSC goal under `strict` while `defi_live` sat unselected in the same file,
        and the only ways to change it were editing JSON or relaunching.
        """
        log = self.query_one("#log", RichLog)
        c = self.roster.contract
        if not name:
            log.write(f"contract [b]{c.name}[/b]  (available: "
                      f"{', '.join(self.roster.contract_profiles) or 'none'})")
            log.write(
                f"  imports  {', '.join(sorted(c.allow_imports)) or '[dim](stdlib only)[/dim]'}\n"
                f"  network  " + (
                    f"[yellow]{', '.join(c.network_allowlist) or 'ANY HOST'}[/yellow]"
                    if c.allow_network else "[dim]blocked[/dim]"
                ) + f"\n  facts    {len(c.reference_facts)} verified constant(s)"
            )
            log.write("  [dim]switch with: [cyan]contract <name>[/cyan][/dim]")
            return

        if self.engine.busy:
            log.write("[red]a run is in flight[/] — pause and stop it before switching")
            return
        try:
            self.roster = Roster({**self.roster._data, "contract_profile": name})
        except KeyError as e:
            log.write(f"[red]{_esc(str(e))}[/]")
            return
        # The engine holds its own reference, and the contract is read per stage.
        self.engine.roster = self.roster
        c = self.roster.contract
        log.write(
            f"[green]contract → [b]{c.name}[/b][/green]  "
            f"imports {', '.join(sorted(c.allow_imports)) or '(stdlib only)'}; "
            f"network " + (
                f"{', '.join(c.network_allowlist) or 'ANY HOST'}"
                if c.allow_network else "blocked"
            ) + f"; {len(c.reference_facts)} fact(s)"
        )
        log.write("  [dim]type your goal again to plan under it[/dim]")
        self._refresh_sidebar()

    async def _plan(self, goal: str) -> None:
        log = self.query_one("#log", RichLog)
        try:
            await self.engine.start(goal)
        except InfeasibleGoal:
            # Already reported in full by the `infeasible` event, with the remedy.
            # Re-printing `InfeasibleGoal('INFEASIBLE: ...')` on top of it made a
            # considered verdict look like an unhandled crash.
            pass
        except Exception as e:  # noqa: BLE001
            log.write(f"[red]planning failed[/] {_esc(repr(e))}")

    # -- command bodies ----------------------------------------------------

    def _cmd_status(self) -> None:
        log = self.query_one("#log", RichLog)
        st = self.engine.status
        if st.run_id is None:
            log.write("[dim]no run yet[/dim]")
            return
        p = self.engine.store.progress(st.run_id)
        log.write(f"run {st.run_id} — [b]{st.state}[/b]  project [dim]{st.project}[/dim]")
        log.write(f"  {p['sealed']} sealed, {p['blocked']} blocked, {p['pending']} pending of {p['total']}")
        log.write(f"  {p['model_seconds']:.0f}s in models, {p['swap_seconds']:.0f}s swapping models")
        if st.stage:
            log.write(f"  now: chunk {st.chunk_idx} / {st.stage} / {st.model}")

    def _cmd_chunks(self) -> None:
        log = self.query_one("#log", RichLog)
        rid = self.engine.status.run_id
        if rid is None:
            log.write("[dim]no run yet[/dim]")
            return
        icon = {"sealed": "[green]✓[/]", "blocked": "[red]✗[/]",
                "active": "[yellow]▶[/]", "pending": "[dim]·[/dim]"}
        for c in self.engine.store.chunks(rid):
            log.write(
                f"  {icon.get(c.status, '?')} [dim]{c.idx}.[/dim] {c.name:<34} "
                f"[dim]{c.module:<20} {c.status} ({c.attempts} attempt(s))[/dim]"
            )

    def _cmd_why(self, rest: str) -> None:
        log = self.query_one("#log", RichLog)
        rid = self.engine.status.run_id
        if rid is None or not rest.isdigit():
            log.write("[red]usage[/] why <chunk number>")
            return
        target = next((c for c in self.engine.store.chunks(rid) if c.idx == int(rest)), None)
        if target is None:
            log.write(f"[red]no chunk {rest}[/]")
            return
        log.write(f"\n[b]chunk {target.idx} — {target.name}[/b]  [dim]{target.status}[/dim]")
        log.write(f"[b]module[/b]     {target.module}")
        log.write(f"[b]spec[/b]       {_esc(target.spec)}")
        log.write(f"[b]acceptance[/b] {_esc(target.acceptance)}")
        if target.last_error:
            log.write("[b red]last failure[/b red]")
            for line in target.last_error.splitlines()[:25]:
                log.write(f"  [dim]{_esc(line)}[/dim]")
        if target.review:
            log.write("[b blue]review[/b blue]")
            for line in target.review.splitlines()[:25]:
                log.write(f"  [dim]{_esc(line)}[/dim]")

    def _cmd_files(self) -> None:
        log = self.query_one("#log", RichLog)
        proj = self.engine.project
        if proj is None:
            log.write("[dim]no project yet[/dim]")
            return
        files = proj.files("**/*.py")
        if not files:
            log.write("[dim]nothing written yet[/dim]")
            return
        log.write(f"[dim]{proj.root}[/dim]")
        for p in files:
            log.write(f"  {proj.rel(p):<40} [dim]{p.stat().st_size:>7} bytes[/dim]")

    def _cmd_last(self, rest: str) -> None:
        """The last prompt and what came back -- the first thing to look at when a
        stage starts behaving oddly."""
        from .inspect import format_call

        log = self.query_one("#log", RichLog)
        parts = rest.split()
        full = "full" in parts
        stage = next((p for p in parts if p != "full"), None)
        row = self.engine.store.last_call(stage=stage, run_id=self.engine.status.run_id)
        if row is None:
            row = self.engine.store.last_call(stage=stage)
        if row is None:
            log.write(f"[dim]no calls logged{f' for {stage}' if stage else ''} yet[/dim]")
            return
        for line in format_call(row, full=full).splitlines():
            log.write(f"[dim]{_esc(line)}[/dim]")

    def _cmd_calls(self, rest: str) -> None:
        from .inspect import format_call_list

        log = self.query_one("#log", RichLog)
        rows = self.engine.store.calls(stage=rest or None, limit=25)
        for line in format_call_list(rows).splitlines():
            log.write(f"[dim]{_esc(line)}[/dim]")

    def _cmd_prompts(self) -> None:
        from .inspect import format_stage_stats

        log = self.query_one("#log", RichLog)
        for line in format_stage_stats(self.engine.store, self.engine.status.run_id).splitlines():
            log.write(f"[dim]{_esc(line)}[/dim]")

    def _cmd_roster(self) -> None:
        log = self.query_one("#log", RichLog)
        log.write(f"[b]policy[/b] {self.roster.policy}   "
                  f"[b]contract[/b] {self.roster.contract.name}")
        for name in ("plan", *STAGES):
            s = self.roster.stage(name)
            if s.is_deterministic:
                log.write(f"  [bold white]{name:<9}[/bold white] [green]deterministic — no model[/green]")
            else:
                mib = self.roster.footprint_mib(s.model)
                log.write(
                    f"  [{STAGE_COLOUR.get(name,'white')}]{name:<9}[/] {s.model:<30} "
                    f"[dim]role={s.role} ~{mib} MiB[/dim]"
                )
        log.write(
            f"[dim]budget {self.roster.budget_mib} MiB"
            + ("  —  one model resident at a time" if self.roster.exclusive_residency else "")
            + "[/dim]"
        )
        for a, b, costs in self.roster.swap_plan():
            verdict = "[yellow]swap[/]" if costs else "[green]no swap[/]"
            log.write(f"  {a} → {b}: {verdict}")

    # -- actions -----------------------------------------------------------

    def action_toggle_pause(self) -> None:
        if self.engine.status.state == "paused":
            self.engine.resume()
        else:
            self.engine.pause()

    def action_show_status(self) -> None:
        self._cmd_status()

    def on_unmount(self) -> None:
        try:
            self.engine.shutdown()
        except Exception:
            pass


def _esc(s: str) -> str:
    """Neutralise Rich markup in text that came from a model or a traceback."""
    return str(s).replace("[", r"\[")


def _wrap(s: str, n: int) -> str:
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def main() -> None:
    LoopApp().run()


if __name__ == "__main__":
    main()
