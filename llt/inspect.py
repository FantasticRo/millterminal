#!/usr/bin/env python3
"""Reading the prompt log back.

The loop stores every model call verbatim -- prompt, answer, token economics, and
what became of the chunk. This module is the read side: the formatting shared by the
`llt.ps1 --last` CLI and the TUI's `last` / `prompts` commands, so both show the same
thing.

WHY `outcome` IS THE COLUMN THAT MATTERS
    A prompt is not good or bad on its own; it is good or bad relative to what
    happened next. A pile of saved prompts is just text. The same prompts joined
    against sealed-vs-blocked is a tuning signal, and that is the whole reason these
    live in SQLite rather than only as markdown sidecars.

WHY `reasoning_tokens` IS THE OTHER ONE
    It has explained two broken stages that were invisible from the answer text:
    gemma spending 3997 of 4000 tokens thinking at `plan`, and deepseek spending
    2496 of 2500 at `review`. Both returned nothing. Neither looked like anything
    other than "slow" until the split was visible.
"""

from __future__ import annotations

import sqlite3
import time

from .state import Store


def _fmt_ts(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def format_call(row: sqlite3.Row, *, full: bool = False, width: int = 100) -> str:
    """One call as readable text: the header, the prompt, the answer."""
    d = dict(row)
    out = (d.get("output") or "").rstrip()
    prompt = (d.get("prompt") or "").rstrip()
    if not full:
        prompt = _clip(prompt, 60)
        out = _clip(out, 40)

    otok = d.get("output_tokens") or 0
    rtok = d.get("reasoning_tokens") or 0
    ctok = 0 if d.get("no_content") else max(0, otok - rtok)
    share = f"{rtok / otok * 100:.0f}%" if otok else "-"
    runaway = "  << RUNAWAY: all budget spent thinking" if d.get("no_content") else ""

    lines = [
        "=" * width,
        f"{d['stage'].upper()}  {d.get('model') or '-'}   role={d.get('role') or '-'}",
        f"  when     {_fmt_ts(d['created_at'])}    run {d['run_id']}"
        + (f"  chunk {d['chunk_id']}" if d.get("chunk_id") else "")
        + (f"  attempt {d['attempt']}" if d.get("attempt") else ""),
        f"  took     {d.get('seconds', 0):.1f}s     ok={bool(d.get('ok'))}"
        f"     outcome={d.get('outcome') or '(pending)'}",
        f"  tokens   {d.get('prompt_tokens') or 0} in / {otok} out"
        f"   = {ctok} answer + {rtok} reasoning ({share} thinking){runaway}",
        "-" * width,
        "PROMPT",
        "-" * width,
        prompt or "(none)",
        "-" * width,
        "OUTPUT",
        "-" * width,
        out or "(empty)",
        "=" * width,
    ]
    return "\n".join(lines)


def _clip(text: str, keep: int) -> str:
    """Show the head and tail of a long block; the middle is rarely the problem."""
    lines = text.splitlines()
    if len(lines) <= keep:
        return text
    head = keep * 2 // 3
    tail = keep - head
    return "\n".join(
        lines[:head] + [f"    ... {len(lines) - keep} lines elided (use --full) ..."] + lines[-tail:]
    )


def format_stage_stats(store: Store, run_id: int | None = None) -> str:
    """The tuning table: where time goes and how much of it is thinking."""
    rows = store.stage_stats(run_id)
    if not rows:
        return "no calls logged yet"

    out = [
        f"{'stage':<10}{'n':>4}{'avg s':>8}{'max s':>8}{'total s':>9}"
        f"{'prompt tok':>12}{'out tok':>9}{'thinking':>10}{'runaway':>9}{'fail':>6}",
        "-" * 85,
    ]
    for r in rows:
        d = dict(r)
        avg_out = d["avg_out"] or 0
        share = (d["avg_reasoning"] or 0) / avg_out * 100 if avg_out else 0
        out.append(
            f"{d['stage']:<10}{d['n']:>4}{d['avg_s']:>8.1f}{d['max_s']:>8.1f}"
            f"{d['total_s']:>9.0f}{d['avg_prompt'] or 0:>12.0f}{avg_out:>9.0f}"
            f"{share:>9.0f}%{d['runaways']:>9}{d['failures']:>6}"
        )

    outcomes = store.outcome_stats(run_id)
    if outcomes:
        out += ["", "calls by what became of their chunk:", "-" * 60]
        for r in outcomes:
            d = dict(r)
            out.append(
                f"  {d['stage']:<10} {d['outcome']:<8} n={d['n']:<4} "
                f"avg {d['avg_s']:>6.1f}s   avg prompt {d['avg_prompt'] or 0:.0f} tok"
            )
        out += [
            "",
            "Read this as: for a stage where 'blocked' rows have much larger prompts or",
            "much higher thinking share than 'sealed' ones, the prompt is the suspect.",
        ]
    return "\n".join(out)


def format_call_list(rows: list[sqlite3.Row], width: int = 100) -> str:
    if not rows:
        return "no matching calls"
    out = [f"{'id':>5}  {'when':<19} {'stage':<9} {'s':>6} {'p.tok':>7} {'think':>6}  outcome"]
    out.append("-" * 72)
    for r in rows:
        d = dict(r)
        otok = d.get("output_tokens") or 0
        rtok = d.get("reasoning_tokens") or 0
        share = f"{rtok / otok * 100:.0f}%" if otok else "-"
        flag = " !" if d.get("no_content") else ""
        out.append(
            f"{d['id']:>5}  {_fmt_ts(d['created_at']):<19} {d['stage']:<9} "
            f"{d.get('seconds', 0):>6.1f} {d.get('prompt_tokens') or 0:>7} {share:>6}"
            f"  {d.get('outcome') or '-'}{flag}"
        )
    return "\n".join(out)
