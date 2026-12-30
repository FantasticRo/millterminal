#!/usr/bin/env python3
r"""The four stages, and the contract each one is held to.

    research -> build -> validate -> review

`validate` is the load-bearing one and it is the only one that decides anything.
It runs no model. It compiles the files, walks their AST for placeholder bodies,
and reads pytest's exit code. That is the whole verdict.

WHY VALIDATE MUST NOT ASK A MODEL
    CLAUDE.md's routing rule: deterministic/exact work goes to Python, never to a
    small model, because small models hallucinate exact work. "Do these tests pass?"
    is exact work. A 7B model asked to review its own output will say it looks
    correct, and the loop will seal a broken chunk and build the next one on top of
    it. The gate is the only thing that makes an unattended local-model build loop
    worth running -- which is also why weakening it to make a red run go green
    defeats the entire exercise.

THE STUB SCAN
    Chelpers' finding #1, generalised: a model that cannot implement something will
    happily return ``{"status": "success"}`` rather than admit it. That passes tests
    the same model wrote and is the single most dangerous output shape here. So a
    function whose body is only ``pass`` / ``...`` / ``return None`` / a canned
    success literal is a validation failure, not a warning. Unimplemented work must
    raise.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import functools
import inspect
import importlib
import io
import os
import pkgutil
import py_compile
import re
import subprocess
import sys
import tempfile
import tokenize
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .backend import DEFAULT_BACKEND, ModelBackend
from .config import Contract, StageSpec
from .llm import LLMResult, call, parse_json
from .parse_clean import clean_section_body
from .procutil import run_bounded
from .prompts import (
    BUILD_PROMPT, BUILD_PROMPT_INREPO, BUILD_PROMPT_INREPO_MULTI, BUILD_SYSTEM,
    FORMAT_FEEDBACK, FORMAT_FEEDBACK_INREPO, FORMAT_FEEDBACK_INREPO_MULTI,
    HISTORY_BLOCK, NO_SECTIONS, PLAN_ADDRESS_REDACTION, PLAN_PROMPT,
    RESEARCH_PROMPT, RETRY_FEEDBACK, REVIEW_FAIL_PROMPT, REVIEW_PASS_PROMPT,
    SPLICE_PROMPT, SPLICE_SYSTEM, WRITABLE_BLOCK,
    PATCH_PROMPT, PATCH_SYSTEM,
)
from .patch_guards import find_duplicate_python_toplevel_defs
from .patch_ops import apply_patch_ops, parse_patch_ops, python_symbol_spans
from .brace_spans import brace_symbol_spans
from .lang_csharp_parse import check_csharp_structure
from .patch_focus import render_focused_patch_context, select_patch_focus_symbols
from .search_replace import apply_search_replace, apply_search_replace_partial, parse_search_replace
from .stream_guard import build_prefill_and_stops
from .mutation_gate import sample_ast_mutants
from .retry_cards import format_retired_hypotheses, select_retry_micro_card
from .preflight_plan import Preflight, all_findings, run_preflight, sanitize_plan
from .net_policy import (
    _HOST_ALLOWLIST_SITECUSTOMIZE,
    _NO_NETWORK_SITECUSTOMIZE,
    _sitecustomize_for,
)

__all__ = ["PATCH_PROMPT", "PATCH_SYSTEM"]
from .sandbox import QUARANTINE, Project, SandboxViolation, is_test_file

# How long a generated test suite may run before we call it hung. Generated code
# with an accidental infinite loop is common enough that this is not paranoia.
PYTEST_TIMEOUT_S = 180

# Used when no roster is in play (unit tests, direct calls). Deliberately the
# strict one: a gate that defaults to permissive is a gate you forget to turn on.
DEFAULT_CONTRACT = Contract()

# The delimiter a build step must emit. Deliberately forgiving about what precedes
# the marker: coder models routinely wrap the whole answer in a ```python fence and
# then comment the delimiters out (`# === FILE: x.py ===`) so the block stays valid
# Python. A strict `^===` anchor threw away otherwise-good modules over that, which
# then burned all three build attempts on a chunk. Observed 2026-08-08 on run 1.
FILE_HEADER = re.compile(r"^[ \t]*(?:#+[ \t]*)?===\s*FILE:\s*(.+?)\s*===[ \t]*$", re.MULTILINE)
FILE_END = re.compile(r"^[ \t]*(?:#+[ \t]*)?===\s*END\s*===[ \t]*$", re.MULTILINE)

# The shape the protocol degrades into when a coder model drops the delimiter
# altogether: one ```python fence per file with the path as a leading comment.
# Observed 2026-08-09 on the `router.py` chunk -- three attempts, a blocked chunk,
# and the code inside the fences was correct and would have passed the gate. The
# 2026-08-08 fix taught FILE_HEADER to accept a *commented* delimiter; this is the
# same instinct one step further out, where the comment REPLACES the delimiter.
#
# Recovering it is a transport-layer repair and nothing more. The files still go
# through py_compile, the stub scan and pytest untouched, so this buys back a
# correct answer without giving the gate anything to forgive.
_FENCE_BLOCK = re.compile(
    r"^[ \t]*```[A-Za-z0-9_+.-]*[ \t]*\n(.*?)(?:^[ \t]*```[ \t]*$|\Z)",
    re.MULTILINE | re.DOTALL,
)
_PATH_COMMENT = re.compile(
    r"^[ \t]*(?:#|//)[ \t]*([A-Za-z0-9_][A-Za-z0-9_./\\-]*\.(?:py|cs|js|mjs|html|css))[ \t]*$"
)
_LOOKS_LIKE_TEST = re.compile(r"^\s*(?:import pytest|from pytest\b)|^\s*def test_", re.MULTILINE)

_CANNED_SUCCESS = re.compile(r"success|\bok\b|todo|not[_ ]?implemented", re.IGNORECASE)


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------

@dataclass
class StageResult:
    stage: str
    ok: bool
    detail: str = ""
    seconds: float = 0.0
    model: str = ""
    payload: object = None
    files: list[str] = field(default_factory=list)
    # The exact bytes sent and received, carried back so the engine can record them
    # against the chunk. Kept on the result rather than logged inside each stage so
    # the stage functions stay free of any store dependency and remain unit-testable.
    prompt: str = ""
    raw: "LLMResult | None" = None


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------



class InfeasibleGoal(RuntimeError):
    """The planner judged the goal impossible under the current contract.

    Raised rather than returned so it cannot be mistaken for an ordinary planning
    failure and retried. Run 3 spent 27.9 minutes and 12 build/review cycles
    discovering this one chunk at a time; the planner can say it in 8 seconds.
    """


def run_plan(
    spec: StageSpec, goal: str, log_dir: Path | None = None,
    contract: Contract | None = None, allow_infeasible: bool = True,
    max_chunks: int | None = None, prompt: str | None = None,
    keep_paths: bool = False, backend: ModelBackend | None = None,
) -> StageResult:
    """Plan a goal into chunks.

    `keep_paths` selects between this module's two callers, which want opposite
    things from a chunk's `module`:

    NATIVE MODE (`keep_paths=False`, the default and the historical behaviour)
        LLT generates standalone modules into a fresh flat workspace. A planned
        path is reduced to a lowercase basename, and duplicate names are made
        unique with `_2`, `_3` suffixes -- otherwise each chunk would overwrite
        the previous one's file and the run would end with a single module.

    IN-REPO MODE (`keep_paths=True`, the kanban `builder: local` adapter)
        Chunks edit files that already exist, inside a real repository, and the
        card's `touch:` globs name them by their repo-relative path. Both native
        behaviours are actively wrong here: flattening turns
        `kanban/kanban_db.py` into `kanban_db.py`, and uniquifying invents
        `kanban_db_2.py` for the second chunk that legitimately edits the same
        module. Neither matches a touch glob, so the sandbox refuses every write.

        That is not hypothetical: `project-c/t17` on 2026-09-08 spent
        570s of GPU time and sealed ZERO chunks, every one of them refused with
        "path 'kanban_db.py' is outside this card's touch: kanban/kanban_db.py".
        Adding two functions to one file is the normal case in an existing
        codebase, so in this mode duplicates are kept as-is and the path the
        planner produced is preserved.
    """
    contract = contract or DEFAULT_CONTRACT
    feasibility = contract.feasibility_text() if allow_infeasible else (
        "DECOMPOSE THIS GOAL. Do not refuse it, do not judge it impossible, and do "
        "not reply with an \"infeasible\" object -- the operator has already decided "
        "it is worth attempting. If some part cannot be built under the rules, plan "
        "the parts that can and leave the rest out. Ignore this line:"
    )
    _prompt = prompt or PLAN_PROMPT.format(
        goal=goal,
        rules=contract.rules_text(),
        feasibility=feasibility,
    )
    res = (backend or DEFAULT_BACKEND).call(spec, _prompt, want_json=True, log_dir=log_dir)
    try:
        data = parse_json(res.text)
    except Exception as e:
        return StageResult("plan", False, f"unparseable plan: {e}", res.seconds, res.model,
                           prompt=_prompt, raw=res)

    if isinstance(data, dict):
        verdict = data.get("infeasible")
        if isinstance(verdict, str) and verdict.strip() and allow_infeasible:
            return StageResult(
                "plan", False, f"INFEASIBLE: {verdict.strip()}", res.seconds, res.model,
                payload="infeasible", prompt=_prompt, raw=res,
            )
        # Models sometimes wrap the array in {"chunks": [...]}.
        data = next((v for v in data.values() if isinstance(v, list)), [])
    if not isinstance(data, list) or not data:
        return StageResult("plan", False, "plan contained no chunks", res.seconds, res.model,
                           prompt=_prompt, raw=res)

    chunks: list[dict] = []
    seen_modules: set[str] = set()
    cap = max_chunks if max_chunks is not None else 8
    for i, item in enumerate(data[:cap], start=1):
        if not isinstance(item, dict):
            continue
        module = str(item.get("module") or f"chunk{i}.py").strip().replace("\\", "/")
        if keep_paths:
            # In-repo: the path IS the identity. Keep the directory and the
            # case, and let several chunks name the same existing file.
            module = module.strip("/") or f"chunk{i}.py"
        else:
            module = Path(module).name.lower() or f"chunk{i}.py"
        if not Path(module).suffix:
            module += ".py"
        # Planners routinely hand every chunk the same module name.
        # mode, left alone, each chunk would overwrite the previous one's file
        # and the run would end with a single module and a lot of wasted GPU
        # time -- so uniqueness is enforced here rather than merely requested in
        # the prompt. In-repo that is exactly backwards: the file already
        # exists, two chunks editing it is normal, and an invented `_2` variant
        # matches no touch glob and cannot be written at all.
        if not keep_paths and module in seen_modules:
            stem = module[:-3]
            n = 2
            while f"{stem}_{n}.py" in seen_modules:
                n += 1
            module = f"{stem}_{n}.py"
        seen_modules.add(module)
        chunks.append({
            "name": str(item.get("name") or f"chunk {i}").strip()[:120],
            "module": module,
            "spec": str(item.get("spec") or "").strip(),
            "acceptance": str(item.get("acceptance") or "").strip(),
        })
    if not chunks:
        return StageResult("plan", False, "plan had no usable chunk objects", res.seconds,
                           res.model, prompt=_prompt, raw=res)
    return StageResult("plan", True, f"{len(chunks)} chunks", res.seconds, res.model,
                       payload=chunks, prompt=_prompt, raw=res)


# ---------------------------------------------------------------------------
# research
# ---------------------------------------------------------------------------



def _prompt_fragment(project: Project, index: int, fallback: str = "") -> str:
    """Return a named profile prompt fragment without changing Python prompts."""
    fragments = project.profile.prompt_fragments
    return fragments[index] if index < len(fragments) else fallback


def run_research(
    spec: StageSpec, goal: str, chunk, project: Project, log_dir: Path | None = None,
    contract: Contract | None = None, backend: ModelBackend | None = None,
) -> StageResult:
    contract = contract or DEFAULT_CONTRACT
    prompt = RESEARCH_PROMPT.format(
        goal=goal, name=chunk.name, spec=chunk.spec,
        acceptance=chunk.acceptance or "(unspecified)",
        existing=project.snapshot(max_bytes=32000),
        facts=contract.facts_text(),
    )
    if project.profile.name != "python":
        language = project.profile.name
        prompt = prompt.replace("PYTHON", language.upper(), 1)
        prompt = prompt.replace(
            "1. The exact Python function/class signatures this chunk should expose, with\n"
            "   Python type hints (int, str, Decimal, bytes -- NOT bigint/number/string).",
            _prompt_fragment(project, 0),
        ).replace(
            "This is Python 3, standard library only. Do not mention JavaScript or TypeScript\n"
            "types, BigInt literals such as 10n, or any npm package.",
            _prompt_fragment(project, 1),
        )
    res = (backend or DEFAULT_BACKEND).call(spec, prompt, log_dir=log_dir)
    if not res.ok:
        return StageResult("research", False, "empty research output", res.seconds, res.model,
                           prompt=prompt, raw=res)
    return StageResult("research", True, res.text[:4000], res.seconds, res.model,
                       payload=res.text, prompt=prompt, raw=res)


# ---------------------------------------------------------------------------
# build (prompt templates & design notes live in llt/prompts.py)
# ---------------------------------------------------------------------------


def _recover_fenced_files(
    text: str, expect: Sequence[str] | None = None
) -> dict[str, str]:
    """Last-resort recovery for an answer that used markdown instead of delimiters.

    Two shapes, in order of how much we can trust them:

    1. Each fence names its file in a leading ``# path.py`` comment. The model told
       us which file is which; take it at its word.
    2. Bare fences with no names. The only paths available are the two the prompt
       asked for, so this is only safe when the shapes line up exactly -- as many
       fences as expected files, and exactly one fence that is recognisably a test
       module. Anything less certain returns nothing and stays a build failure:
       guessing wrong here would write a test file into the module that the next
       chunk imports, which is worse than the honest failure it replaces.
    """
    blocks = [b for b in _FENCE_BLOCK.findall(text) if b.strip()]
    if not blocks:
        return {}

    named: dict[str, str] = {}
    unnamed: list[str] = []
    for body in blocks:
        lines = body.split("\n")
        first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
        m = _PATH_COMMENT.match(lines[first]) if first is not None else None
        if m:
            path = m.group(1).replace("\\", "/")
            assert first is not None
            cleaned = clean_section_body("\n".join(lines[first + 1:]))
            if cleaned:
                named[path] = cleaned
        else:
            unnamed.append(clean_section_body(body))
    unnamed = [body for body in unnamed if body]
    if named:
        return named

    if not expect or len(unnamed) != len(expect):
        return {}
    wanted = [str(p).replace("\\", "/") for p in expect]
    if len(wanted) == 1:
        # Unambiguous single-file in-repo build: one fence wrapping the whole reply.
        if re.match(r"^\s*```[A-Za-z0-9_+.-]*[ \t]*\n.*\n```\s*$", text, re.DOTALL):
            return {wanted[0]: unnamed[0].strip("\n") + "\n"}
        return {}
    tests = [p for p in wanted if p.startswith("tests/") or Path(p).name.startswith("test_")]
    mods = [p for p in wanted if p not in tests]
    if len(tests) != 1 or len(mods) != 1:
        return {}
    flags = [bool(_LOOKS_LIKE_TEST.search(b)) for b in unnamed]
    if sum(flags) != 1:
        return {}
    return {
        (tests[0] if is_test else mods[0]): body.strip("\n") + "\n"
        for body, is_test in zip(unnamed, flags)
    }


def parse_files(text: str, expect: Sequence[str] | None = None) -> dict[str, str]:
    """Pull ``=== FILE: path ===`` sections out of a model response.

    A delimiter protocol rather than JSON, because embedding a source file in JSON
    means the model has to escape every quote and newline correctly, and a 7B model
    does not. Delimiters degrade gracefully: a mangled one loses one file instead of
    the whole response.

    ``expect`` is the file list the prompt asked for. It is used only by the
    markdown-recovery fallback below, and only when the delimiters are missing
    entirely.
    """
    text = text or ""
    # Peel one outer code fence wrapping the whole response before looking for
    # delimiters, so a fenced answer parses identically to a bare one.
    stripped = text.strip()
    if stripped.startswith("```"):
        inner = re.sub(r"^```[a-zA-Z]*[ \t]*\n", "", stripped)
        inner = re.sub(r"\n```\s*$", "\n", inner)
        if FILE_HEADER.search(inner):
            text = inner

    out: dict[str, str] = {}
    marks = list(FILE_HEADER.finditer(text))
    for i, m in enumerate(marks):
        path = m.group(1).strip().strip("`\"'").replace("\\", "/")
        start = m.end()
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = FILE_END.split(text[start:end])[0]
        for fence_match in _FENCE_BLOCK.finditer(body):
            lines = fence_match.group(1).split("\n")
            first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
            if first is not None and _PATH_COMMENT.match(lines[first]):
                body = body[:fence_match.start()]
                break
        body = clean_section_body(body)
        if path and body:
            out[path] = body

    if expect:
        missing = [str(p).replace("\\", "/") for p in expect if str(p).replace("\\", "/") not in out]
        if missing:
            recovered = _recover_fenced_files(text, missing)
            out.update({path: body for path, body in recovered.items() if path in missing})
    return out or _recover_fenced_files(text, expect)


def _backend_call(backend, spec, prompt, *, system, log_dir, expect=None,
                  is_splice=False, is_patch=False):
    """Call the backend, passing prefill/stops only if its `call` accepts them."""
    be = backend or DEFAULT_BACKEND
    kwargs = dict(system=system, log_dir=log_dir)
    try:
        params = inspect.signature(be.call).parameters
    except (TypeError, ValueError):
        params = {}
    var_kw = any(p.kind is p.VAR_KEYWORD for p in params.values())
    ps = build_prefill_and_stops(expect, is_splice=is_splice, is_patch=is_patch)
    if ps.get("prefill") and (var_kw or "prefill" in params):
        kwargs["prefill"] = ps["prefill"]
    if ps.get("stops") and (var_kw or "extra_stops" in params):
        kwargs["extra_stops"] = ps["stops"]
    return be.call(spec, prompt, **kwargs)


def _prioritized_focus_symbols(
    spans: dict[str, list[int]],
    primary_queries: Sequence[str],
    fallback_query: str = "",
    max_symbols: int = 10,
) -> list[str]:
    """Select focused symbols prioritizing functions/methods over constants, and review/card text over ref noise."""
    if not spans:
        return []
    class_parents = {
        k.split(".", 1)[0] for k in spans if "." in k
    }
    func_spans = {
        k: v for k, v in spans.items()
        if k not in class_parents and not (k.isupper() or (k.startswith("_") and k[1:].isupper()))
    }
    const_spans = {
        k: v for k, v in spans.items()
        if k not in class_parents and k not in func_spans
    }
    search_pool = func_spans or spans

    ordered_all = sorted(spans, key=lambda n: (int(spans[n][0]), int(spans[n][1]), n))
    chosen: list[str] = []
    for q in primary_queries:
        if not q:
            continue
        hits = select_patch_focus_symbols(search_pool, q, neighbor_radius=0, max_symbols=max_symbols)
        for h in hits:
            if h not in chosen and len(chosen) < max_symbols:
                chosen.append(h)
        if const_spans and len(chosen) < max_symbols:
            chits = select_patch_focus_symbols(const_spans, q, neighbor_radius=0, max_symbols=3)
            for h in chits:
                if h not in chosen and len(chosen) < max_symbols:
                    chosen.append(h)
    if len(chosen) < max_symbols and fallback_query:
        hits = select_patch_focus_symbols(search_pool, fallback_query, neighbor_radius=0, max_symbols=max_symbols)
        for h in hits:
            if h not in chosen and len(chosen) < max_symbols:
                chosen.append(h)

    # Add +-1 neighbors around direct hits while room remains, skipping whole-class umbrella spans
    idx_map = {n: i for i, n in enumerate(ordered_all)}
    direct = list(chosen)
    for h in direct:
        if len(chosen) >= max_symbols:
            break
        pos = idx_map.get(h, -1)
        for nb in (pos - 1, pos + 1):
            if 0 <= nb < len(ordered_all) and len(chosen) < max_symbols:
                cand = ordered_all[nb]
                if cand not in class_parents and cand not in chosen:
                    chosen.append(cand)

    return [n for n in ordered_all if n in set(chosen)]


def _symbol_spans_for_profile(source: str, profile_name: str) -> dict:
    """Symbol line spans for the language of the module being patched."""
    if profile_name == "python":
        return python_symbol_spans(source)
    if profile_name in ("csharp", "web"):
        return brace_symbol_spans(source, profile_name)
    return {}


def _check_patched_syntax(new_source: str, module: str, profile_name: str) -> str | None:
    """Return a description of a syntax problem in patched source, or None."""
    if profile_name == "python":
        try:
            ast.parse(new_source, filename=module)
        except SyntaxError as e:
            ln = e.lineno or 1
            plines = new_source.splitlines()
            lo, hi = max(1, ln - 3), min(len(plines), ln + 3)
            snippet = "\n".join(f"{i:4d}| {plines[i - 1]}" for i in range(lo, hi + 1))
            return f"patched {module} has SyntaxError at line {e.lineno}: {e.msg}\n{snippet}"
        dups = find_duplicate_python_toplevel_defs(new_source)
        if dups:
            return f"patched {module} has duplicate top-level definitions: {', '.join(dups)}"
        return None
    if profile_name == "csharp":
        errors = check_csharp_structure(new_source, allow_not_implemented=True)
        if errors:
            return f"patched {module} has C# structure errors: " + "; ".join(errors[:5])
    return None


def _format_retry_feedback(
    failure: str,
    review: str,
    history: Sequence[str] | None,
    *,
    mode: str,
    module: str,
) -> str:
    """Build retry feedback with retired hypotheses + error-triggered micro-card."""
    prior = list(history or [])
    if review and prior and prior[-1].strip() == review.strip():
        prior = prior[:-1]
    hist = format_retired_hypotheses(prior, for_reviewer=False)
    card = select_retry_micro_card(failure, mode=mode, module=module)
    if card:
        hist = (hist + "\n" + card + "\n") if hist else ("\n" + card + "\n")
    return RETRY_FEEDBACK.format(
        failure=failure[:3000], review=review[:2000], history=hist
    )


def _run_build_auto_patch(
    spec: StageSpec, goal: str, chunk, project: Project, module: str, spans: dict,
    *, research: str = "", failure: str = "", review: str = "",
    log_dir: Path | None = None, contract: Contract | None = None,
    history: list[str] | None = None, backend: ModelBackend | None = None,
) -> StageResult:
    """Edit an existing large module through symbol patch blocks, not a rewrite."""
    contract = contract or DEFAULT_CONTRACT
    source = (project.root / module).read_text(encoding="utf-8", errors="replace")
    ref_fn = getattr(project, "_reference_text", None)
    ref_text = ref_fn(32_000) if callable(ref_fn) else ""
    focus_syms = _prioritized_focus_symbols(
        spans,
        primary_queries=[review, failure, f"{goal}\n{chunk.name}\n{chunk.spec}\n{chunk.acceptance or ''}"],
        fallback_query=ref_text[:12_000],
        max_symbols=10,
    )
    numbered = render_focused_patch_context(source, spans, focus_syms) + ref_text
    feedback = (
        _format_retry_feedback(failure, review, history, mode="patch", module=module)
        if failure else ""
    )
    prompt = PATCH_PROMPT.format(
        goal=goal, name=chunk.name, spec=chunk.spec,
        acceptance=chunk.acceptance or "(unspecified)",
        module=module,
        symbols=", ".join(spans),
        context=numbered,
        research=research[:2500] or "(none)",
        facts=contract.facts_text(),
        feedback=feedback,
        rules=contract.rules_text(
            _first_party_names(project), profile_name=project.profile.name
        ),
    )
    res = _backend_call(backend, spec, prompt, system=PATCH_SYSTEM, log_dir=log_dir,
                        expect=[module], is_patch=True)
    reply_text = res.text or ""
    sr_blocks = parse_search_replace(reply_text)
    ops = parse_patch_ops(reply_text) if not sr_blocks else []
    partial_note = ""
    if sr_blocks:
        try:
            new_source, applied_n, skipped = apply_search_replace_partial(source, sr_blocks)
            if skipped:
                if _check_patched_syntax(new_source, module, project.profile.name):
                    return StageResult("build", False, f"patch could not be applied: {skipped[0]}",
                                       res.seconds, res.model, prompt=prompt, raw=res)
                partial_note = f" ({applied_n}/{len(sr_blocks)} blocks applied; skipped: {skipped[0]})"
        except ValueError as e:
            return StageResult("build", False, f"patch could not be applied: {e}",
                               res.seconds, res.model, prompt=prompt, raw=res)
    elif ops:
        try:
            new_source = apply_patch_ops(source, ops, spans, allow_append_new=True)
        except ValueError as e:
            return StageResult("build", False, f"patch could not be applied: {e}",
                               res.seconds, res.model, prompt=prompt, raw=res)
    else:
        files = parse_files(reply_text, expect=[module])
        if module not in files:
            return StageResult(
                "build", False, NO_SECTIONS + "\n\n" + reply_text[:1500],
                res.seconds, res.model, prompt=prompt, raw=res,
            )
        new_source = files[module]
    if new_source == source.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n") + "\n":
        return StageResult("build", False, f"patch produced no change to {module}",
                           res.seconds, res.model, prompt=prompt, raw=res)
    problem = _check_patched_syntax(new_source, module, project.profile.name)
    if problem:
        return StageResult("build", False, problem, res.seconds, res.model,
                           prompt=prompt, raw=res)
    try:
        rec = project.write(module, new_source)
    except SandboxViolation as e:
        return StageResult("build", False, f"refused write: {e}", res.seconds, res.model,
                           prompt=prompt, raw=res)
    return StageResult(
        "build", True, f"patched {rec.rel}{partial_note}", res.seconds, res.model,
        files=[rec.rel], prompt=prompt, raw=res,
    )


def run_build(
    spec: StageSpec, goal: str, chunk, project: Project,
    research: str = "", failure: str = "", review: str = "",
    log_dir: Path | None = None, contract: Contract | None = None,
    history: list[str] | None = None, backend: ModelBackend | None = None,
) -> StageResult:
    contract = contract or DEFAULT_CONTRACT
    module = chunk.module or f"chunk{chunk.idx}.py"

    splice = project.splice_targets.get(module)
    if splice is not None:
        return _run_build_splice(
            spec, goal, chunk, project, module, splice,
            research=research, failure=failure, review=review,
            log_dir=log_dir, contract=contract, history=history, backend=backend,
        )

    # A project carrying `allow_globs` is the kanban adapter's in-repo jail; a
    # native LLT workspace never sets them. See BUILD_PROMPT_INREPO.
    in_repo = bool(getattr(project, "allow_globs", ()))
    atomic_files: list[str] = []
    if in_repo:
        raw_atomic = list(getattr(project, "atomic_chunk_files", ()) or ())
        if len(raw_atomic) > 1 and module in raw_atomic:
            atomic_files = raw_atomic
            test_path = ""
        else:
            # LLT's native pairing is right -- a module and the test that proves it
            # are written and validated TOGETHER, because `run_validate` judges a
            # chunk by running pytest over what it owns, and a module owning only
            # itself collects no tests and can never pass. What was wrong was the
            # PATH: `tests/test_<stem>.py` exists in a fresh workspace and nowhere
            # in a repository. The card already names its test file, so use that.
            # A chunk whose own module IS the test file has nothing to pair with
            # and correctly writes one file.
            mates = [t for t in project.card_test_files() if t != module]
            test_path = mates[0] if len(mates) == 1 else ""
    else:
        test_path = f"tests/test_{Path(module).stem}.py"

    min_bytes = getattr(project, "auto_patch_min_bytes", 0) or 0
    if in_repo and not atomic_files and not test_path and min_bytes > 0:
        target = project.root / module
        try:
            is_target = getattr(project, "is_auto_patch_target", None)
            eligible = is_target(module) if callable(is_target) else True
            retry_patch = getattr(project, "_retry_patch_module", None) == module
            size_ok = target.is_file() and (
                target.stat().st_size >= min_bytes or (retry_patch and target.stat().st_size >= 256)
            )
            if (eligible or retry_patch) and size_ok:
                spans = _symbol_spans_for_profile(
                    target.read_text(encoding="utf-8", errors="replace"),
                    project.profile.name)
                if spans:
                    return _run_build_auto_patch(
                        spec, goal, chunk, project, module, spans,
                        research=research, failure=failure, review=review,
                        log_dir=log_dir, contract=contract, history=history,
                        backend=backend,
                    )
        except OSError:
            pass

    feedback = ""
    if failure.startswith(NO_SECTIONS):
        # `atomic_files` / `test_path` decide how many files were asked for.
        if atomic_files:
            feedback = FORMAT_FEEDBACK_INREPO_MULTI.format(
                file_count=len(atomic_files),
                file_headers="\n".join(f"=== FILE: {p} ===" for p in atomic_files),
            )
        elif test_path:
            feedback = FORMAT_FEEDBACK.format(module=module, test_path=test_path)
        else:
            feedback = FORMAT_FEEDBACK_INREPO.format(module=module)
        card = select_retry_micro_card(failure, mode="whole", module=module)
        if card:
            feedback = feedback.rstrip("\n") + "\n\n" + card + "\n"
    elif failure:
        feedback = _format_retry_feedback(
            failure, review, history, mode="whole", module=module
        )

    fields = dict(
        goal=goal, name=chunk.name, spec=chunk.spec,
        acceptance=chunk.acceptance or "(unspecified)",
        module=module,
        research=research[:2500] or "(none)",
        existing=project.snapshot(max_bytes=32000),
        facts=contract.facts_text(),
        feedback=feedback,
        rules=contract.rules_text(
            _first_party_names(project), profile_name=project.profile.name
        ),
    )
    if atomic_files:
        prompt = BUILD_PROMPT_INREPO_MULTI.format(
            file_count=len(atomic_files),
            file_list=", ".join(atomic_files),
            file_blocks="\n".join(
                f"=== FILE: {p} ===\n<complete source for {p}>" for p in atomic_files
            ),
            **fields,
        )
        expect = list(atomic_files)
    elif test_path:
        prompt = BUILD_PROMPT.format(test_path=test_path, **fields)
        expect = [module, test_path]
    else:
        prompt = BUILD_PROMPT_INREPO.format(**fields)
        expect = [module]
    system = BUILD_SYSTEM
    if project.profile.name != "python":
        prompt = prompt.replace("Python", project.profile.name.upper(), 1)
        prompt = prompt.replace("pytest test file", _prompt_fragment(project, 2, "test file"), 1)
        system = system.replace("Python", project.profile.name.upper())
        extra = _prompt_fragment(project, 3)
        if extra:
            prompt += "\n\n" + extra
    res = _backend_call(backend, spec, prompt, system=system, log_dir=log_dir, expect=expect)
    files = parse_files(res.text, expect=expect)
    if not files:
        # `prompt` and `raw` are carried here like every other return path. They
        # were missing until 2026-08-09, which made the one failure with no files
        # to inspect also the one with no prompt to inspect -- the hardest build
        # failure to diagnose stored the least evidence about itself.
        return StageResult(
            "build", False,
            NO_SECTIONS + "\n\n" + res.text[:1500],
            res.seconds, res.model, prompt=prompt, raw=res,
        )

    written: list[str] = []
    autofixed: list[str] = []
    for rel, body in files.items():
        if rel.endswith(".py"):
            body, fixes = _autofix_shadowed_imports(project, body)
            autofixed += [f"{rel}: {f}" for f in fixes]
        try:
            rec = project.write(rel, body)
            written.append(rec.rel)
        except SandboxViolation as e:
            return StageResult("build", False, f"refused write: {e}", res.seconds, res.model,
                               prompt=prompt, raw=res)
    note = ("; autofixed shadowed import(s): " + "; ".join(autofixed)) if autofixed else ""

    # Native mode pairs every module with a test and refuses a build that skipped
    # it. In-repo the test file is its own planned chunk at the repo's own path,
    # so there is no `tests/` file to require -- demanding one here is what made
    # the whole of t17 unbuildable even after its paths were correct.
    # A build asked for a test file must produce it. Checked against the path
    # actually requested rather than a `tests/` prefix, which names nothing in a
    # repository. When no test was asked for -- a chunk whose own module IS the
    # test file -- there is nothing to require.
    if atomic_files:
        missing = [p for p in atomic_files if p not in written]
        if missing:
            return StageResult(
                "build", False,
                f"missing required atomic file(s): {', '.join(missing)} (got {written})",
                res.seconds, res.model, files=written, prompt=prompt, raw=res,
            )
    if test_path and test_path not in written:
        return StageResult(
            "build", False, f"no test file written (got {written})", res.seconds, res.model,
            files=written, prompt=prompt, raw=res,
        )
    return StageResult(
        "build", True, f"wrote {', '.join(written)}{note}", res.seconds, res.model,
        files=written, prompt=prompt, raw=res,
    )


def _run_build_splice(
    spec: StageSpec, goal: str, chunk, project: Project, module: str, splice: dict,
    *, research: str = "", failure: str = "", review: str = "",
    log_dir: Path | None = None, contract: Contract | None = None,
    history: list[str] | None = None, backend: ModelBackend | None = None,
) -> StageResult:
    """The splice half of `run_build`: ask for the replacement function(s) only.

    The reply is handed to `project.write` untouched -- splicing it into the
    rest of the file is `write_transform`'s job (t44), not this stage's. A
    `SandboxViolation` from that write (the function named was not found, or
    the replacement did not parse) is reported as an ordinary build failure,
    the same way a refused whole-file write already is, rather than left to
    propagate as an unhandled exception.
    """
    contract = contract or DEFAULT_CONTRACT
    qualnames = [str(q) for q in (splice.get("qualnames") or [])]
    qualnames_text = ", ".join(f"`{q}`" for q in qualnames) or "the function this chunk implements"
    context = splice.get("context") or "(no context supplied)"

    feedback = (
        _format_retry_feedback(failure, review, history, mode="splice", module=module)
        if failure else ""
    )

    prompt = SPLICE_PROMPT.format(
        goal=goal, name=chunk.name, spec=chunk.spec,
        acceptance=chunk.acceptance or "(unspecified)",
        module=module,
        qualnames=qualnames_text,
        research=research[:2500] or "(none)",
        context=context,
        facts=contract.facts_text(),
        feedback=feedback,
        rules=contract.rules_text(
            _first_party_names(project), profile_name=project.profile.name
        ),
    )
    system = SPLICE_SYSTEM
    if project.profile.name != "python":
        prompt = prompt.replace("plain Python code", _prompt_fragment(project, 0, "source code"), 1)
        system = system.replace("Python", project.profile.name.upper())
        extra = _prompt_fragment(project, 3)
        if extra:
            prompt += "\n\n" + extra
    res = _backend_call(backend, spec, prompt, system=system, log_dir=log_dir,
                        expect=[module], is_splice=True)
    if not res.text or not res.text.strip():
        return StageResult(
            "build", False, "model produced no replacement source",
            res.seconds, res.model, prompt=prompt, raw=res,
        )
    try:
        rec = project.write(module, res.text)
    except SandboxViolation as e:
        return StageResult(
            "build", False, f"refused write: {e}", res.seconds, res.model,
            prompt=prompt, raw=res,
        )
    return StageResult(
        "build", True, f"wrote {rec.rel}", res.seconds, res.model,
        files=[rec.rel], prompt=prompt, raw=res,
    )


# ---------------------------------------------------------------------------
# validate  -- no model, ever
# ---------------------------------------------------------------------------


# Structural gates live in gates_python; imported here for backwards compatibility.
from .gates_python import (
    Finding, Debris, as_debris, _split_findings, _compile_check, _is_stub_body,
    _EVM_ADDRESS, _BECH32_ADDRESS, _fabricated_address, _fabricated_bech32,
    _fabrication_advice, _fabrication_scan, _local_module_names,
    _bare_module_names, _shadowed_folders, _first_party_names, _import_scan,
    _autofix_shadowed_imports, _module_symbols, _symbol_scan, _defined_names,
    _missing_import_scan, _PLACEHOLDER_COMMENT, _project_files,
    _placeholder_comment_scan, _SECRET_HINTS, _is_secret_name, _secret_leak_scan,
    _exposed_taint, _assertion_scan, _stub_scan, _language_agnostic_checks,
    _python_structural_checks, _structural_checks,
)


def _run_pytest(project: Project, contract: Contract | None = None,
                paths: Collection[str] | None = None) -> tuple[int, str, int]:
    """Run the project's tests. Returns (exit_code, output, tests_collected).

    `paths` restricts pytest to those files (a Kanban card's own tests).
    Omitting it keeps the original whole-project run.
    """
    contract = contract or DEFAULT_CONTRACT
    if paths is None:
        targets = [str(project.root)]
    else:
        targets = [str(project.root / p) for p in paths] or [str(project.root)]
    with tempfile.TemporaryDirectory(prefix="llt_pytest_") as tmp:
        path_parts = [str(project.root)]
        policy = _sitecustomize_for(contract)
        if policy:
            (Path(tmp) / "sitecustomize.py").write_text(policy, encoding="utf-8")
            path_parts.insert(0, tmp)
        try:
            proc = run_bounded(
                [
                    sys.executable, "-m", "pytest", "-q", "--tb=short",
                    "-p", "no:cacheprovider",
                    "--rootdir", str(project.root),
                    # A blocked chunk's files live here. They are kept for
                    # inspection but must not break collection for later chunks.
                    "--ignore", str(project.root / QUARANTINE),
                    *targets,
                ],
                cwd=str(project.root),
                timeout_s=PYTEST_TIMEOUT_S,
                env={
                    **_clean_env(),
                    "PYTHONPATH": os.pathsep.join(path_parts),
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "TMPDIR": tmp, "TEMP": tmp, "TMP": tmp,
                },
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            return 1, f"pytest exceeded {PYTEST_TIMEOUT_S}s and was killed (probable infinite loop)", 0

    collected = 0
    m = re.search(r"(\d+) (?:passed|failed|error)", out)
    if m:
        collected = sum(int(n) for n in re.findall(r"(\d+) (?:passed|failed|errors?)", out))
    return rc, out, collected


def _clean_env() -> dict:
    keep = {
        "PATH", "SYSTEMROOT", "COMSPEC", "WINDIR", "PATHEXT",
        "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "LANG",
    }
    return {k: v for k, v in os.environ.items() if k in keep}


# A pytest short-summary line, which names the file the failure is in.
_PYTEST_BLAME = re.compile(r"^(?:FAILED|ERROR)\s+([^\s:]+\.py)", re.MULTILINE)
#: pytest's collection-time banner, which is printed instead of a short summary
#: and so is invisible to `_PYTEST_BLAME`. Covers both wordings pytest uses.
_PYTEST_CONFTEST_BLAME = re.compile(
    r"(?:while loading conftest|error loading conftest)\s*'?\"?([^'\"\n]+\.py)",
    re.IGNORECASE)


def _pytest_blames(out: str) -> set[str]:
    """Files pytest named in its short summary. Empty means 'could not tell'.

    Two shapes, because a collection failure never reaches the short summary:
    the `FAILED`/`ERROR <file>` lines of a completed run, and the
    "ImportError while loading conftest '<abs path>'" banner pytest prints
    INSTEAD of running anything. Without the second, a broken foreign conftest
    was unattributable, and `run_validate` blamed the chunk for it.
    """
    blamed = {m.group(1).replace("\\", "/").lstrip("./")
              for m in _PYTEST_BLAME.finditer(out)}
    for m in _PYTEST_CONFTEST_BLAME.finditer(out):
        # An absolute path here; only its basename is comparable to the
        # project-relative names in `owned`, and conftest.py is unambiguous.
        blamed.add(m.group(1).replace("\\", "/").rsplit("/", 1)[-1])
    return blamed


def run_validate(
    project: Project, chunk=None, contract: Contract | None = None,
    owned: Collection[str] | None = None,
) -> StageResult:
    """The gate. Exit codes and AST facts only -- no model is consulted.

    `owned` is the set of files the chunk under test actually wrote. Findings
    outside it come back as a :class:`Debris` verdict rather than as this chunk's
    failure -- see :class:`Finding` for the run that made that distinction
    necessary. Omitting it keeps the original whole-project behaviour, so nothing
    is forgiven by default.
    """
    import time as _t
    contract = contract or DEFAULT_CONTRACT
    started = _t.monotonic()

    for headline, runner in _structural_checks(project, contract):
        problems = runner()
        if not problems:
            continue
        mine, foreign = _split_findings(problems, owned)
        if foreign and not mine:
            return StageResult(
                "validate", False, headline + "\n".join(foreign),
                _t.monotonic() - started,
                payload=Debris(
                    files=tuple(dict.fromkeys(f.rel for f in foreign)),
                    findings=tuple(str(f) for f in foreign),
                    headline=headline,
                ),
            )
        # Mixed: the chunk has a real defect of its own. That is the honest verdict
        # to give it, and the foreign file surfaces on the next pass once this one
        # is fixed -- never the other way round, or a dirty workspace could mask a
        # broken chunk.
        return StageResult(
            "validate", False, headline + "\n".join(mine or problems),
            _t.monotonic() - started,
        )

    paths = owned
    if owned is not None and getattr(project, "read_only_tests", None):
        paths = list(owned) + [t for t in project.read_only_tests() if t not in owned]
    rc, out, collected = (project.profile.run_tests or _run_pytest)(project, contract, paths=paths)
    tail = "\n".join(out.strip().splitlines()[-80:])
    blame_parser = project.profile.parse_blames or _pytest_blames
    read_only = (set(project.read_only_tests())
                 if getattr(project, "read_only_tests", None) else set())

    if collected == 0:
        runner_name = "dotnet test" if project.profile.name == "csharp" else "pytest"
        if project.profile.name == "web" and not any(
            str(path).endswith(".py")
            for path in (project.read_only_tests() if project.read_only_tests else [])
        ):
            runner_name = "node --test"
        # lands here, not in the `rc != 0` branch below, because nothing was
        # collected -- and "a chunk is not done until a real test exercises it"
        # is then said to a chunk that DID write its test. A broken foreign
        # `conftest.py` is the type case: pytest loads it even when the run is
        # scoped to this chunk's paths, so one unrelated bad file fails every
        # chunk in the project with a message pointing at the wrong author.
        # That is precisely the misattribution `Debris` exists to prevent; it
        # was simply never wired into this branch.
        blamed = blame_parser(out)
        _, foreign_files = _split_files(
            blamed, None if owned is None else set(owned) | read_only)
        if blamed and len(foreign_files) == len(blamed):
            return StageResult(
                "validate", False,
                f"{runner_name} could not collect:\n" + tail,
                _t.monotonic() - started,
                payload=Debris(
                    files=tuple(sorted(foreign_files)),
                    findings=(f"{runner_name} could not collect because of "
                              f"{', '.join(sorted(foreign_files))}",),
                    headline=f"{runner_name} could not collect:\n",
                ),
            )
        return StageResult(
            "validate", False,
            f"{runner_name} collected no tests -- a chunk is not done until a real test "
            "exercises it:\n" + tail,
            _t.monotonic() - started,
        )
    if rc != 0:
        runner_name = "dotnet test" if project.profile.name == "csharp" else "pytest"
        if project.profile.name == "web" and not any(
            str(path).endswith(".py")
            for path in (project.read_only_tests() if project.read_only_tests else [])
        ):
            runner_name = "node --test"
        blamed = blame_parser(out)
        _, foreign_files = _split_files(
            blamed, None if owned is None else set(owned) | read_only)
        # Only when pytest named files AND none of them are this chunk's. A summary
        # we could not parse is never read as innocence.
        if blamed and len(foreign_files) == len(blamed):
            return StageResult(
                "validate", False, f"{runner_name} exited {rc}:\n{tail}",
                _t.monotonic() - started,
                payload=Debris(
                    files=tuple(sorted(foreign_files)),
                    findings=(f"{runner_name} exited {rc} in {', '.join(sorted(foreign_files))}",),
                    headline=f"{runner_name} exited {rc}:\n",
                ),
            )
        return StageResult(
            "validate", False, f"{runner_name} exited {rc}:\n{tail}", _t.monotonic() - started
        )

    if (
        contract.mutation_check and project.profile.name == "python"
        and not (project.read_only_tests() if getattr(project, "read_only_tests", None) else ())
    ):
        verdict = _mutation_verdict(project, chunk, contract, paths)
        if verdict:
            return StageResult("validate", False, verdict, _t.monotonic() - started)

    return StageResult(
        "validate", True, f"{collected} test(s) passed\n{tail}", _t.monotonic() - started
    )


def _mutation_verdict(project: Project, chunk, contract: Contract, paths) -> str:
    """Non-empty message when every sampled AST mutant of the module survives."""
    module = getattr(chunk, "module", "") if chunk is not None else ""
    if not module or not module.endswith(".py") or is_test_file(module):
        return ""
    target = project.root / module
    if not target.is_file():
        return ""
    original = target.read_bytes()
    mutants = sample_ast_mutants(
        original.decode("utf-8", errors="replace"), int(contract.mutation_max_count))
    if not mutants:
        return ""
    try:
        for m in mutants:
            target.write_bytes(m["source"].encode("utf-8"))
            rc, _out, _n = _run_pytest(project, contract, paths=paths)
            if rc != 0:
                return ""
    finally:
        target.write_bytes(original)
    return ("the tests are tautological (all sampled AST mutants still passed): "
            "strengthen assertions against concrete expected values")


def _split_files(rels: Collection[str], owned: Collection[str] | None) -> tuple[set, set]:
    """(owned, foreign) split of bare path strings."""
    if owned is None:
        return set(rels), set()
    have = {str(o).replace("\\", "/").lstrip("./") for o in owned}
    return {r for r in rels if r in have}, {r for r in rels if r not in have}


# ---------------------------------------------------------------------------
# review
# ---------------------------------------------------------------------------

# Failures that already name their own cause in the first line. Sending one of
# these to a 14B reasoning model buys a restatement, not a diagnosis.
#
# MEASURED, run 3: at least 5 of 12 reviews spent 60-160s explaining something
# pytest had said in one line -- three of them concluding "install pytest-mock",
# which the builder is forbidden to do. Review remains mandatory for anything
# genuinely ambiguous (a wrong result, a bad assertion, a logic error), which is
# the case where reading a real failure is worth a reasoning model.
_SELF_EXPLANATORY = re.compile(
    r"ModuleNotFoundError|ImportError|\bNameError\b|SyntaxError|IndentationError|"
    r"TabError|fixture '\w+' not found|"
    # our own deterministic gate verdicts: the message IS the fix
    r"^forbidden imports|^does not compile|^placeholder implementations found|"
    r"^the code says of itself|^a secret is being returned|^invented constants found|"
    r"^the tests do not assert enough|^pytest collected no tests|"
    r"^imported names that do not exist|^used without importing|"
    r"^(?:csharp|web) structural check failed:|\berror CS\d+:|"
    r"^(?:dotnet test|node --test) collected no tests",
    re.MULTILINE,
)


def is_self_explanatory(detail: str) -> bool:
    """True when the failure text already names its own cause and fix."""
    return bool(_SELF_EXPLANATORY.search(detail or ""))


# Any supported source path mentioned in a failure message, however punctuated.
_MENTIONED_PY = re.compile(r"[\w./\\-]+\.(?:py|cs|js|mjs|html|css)\b")


def mentioned_files(detail: str) -> set[str]:
    """Every supported source path a failure message points at."""
    return {
        m.group(0).replace("\\", "/").lstrip("./")
        for m in _MENTIONED_PY.finditer(detail or "")
    }


def is_unactionable(detail: str, owned: Collection[str]) -> bool:
    """True when a diagnosis names files, and none of them are this chunk's.

    A build may write only its own module and test -- BUILD_PROMPT's output format
    is a hardcoded two-file list -- so feedback pointing exclusively somewhere else
    cannot be acted on, and an unchanged rebuild is the correct response to it
    rather than evidence of a model ignoring instructions. Run 10 blocked two
    chunks for exactly that.

    The bar is deliberately "names files, but not mine", not "does not name mine".
    A failure that names no file at all ("wrong answer") is ordinary feedback the
    builder is expected to act on, and re-emitting the same bytes against it is
    the stagnation the guard was written for.
    """
    mentioned = mentioned_files(detail)
    if not mentioned:
        return False
    mine = {str(o).replace("\\", "/").lstrip("./") for o in owned if o}
    return not (mentioned & mine)







def writable_block(project: Project, chunk) -> str:
    """Tell the reviewer which files a fix may touch (in-repo jails only).

    WHY (flint trial, project-g/t07, 2026-11-15). The fixed spec test asserted
    `"/api/cost" in telemetry.server.ROUTES`, which the module satisfies by calling
    `register()` at import. The reviewer, never told the jail, prescribed editing
    `telemetry/server.py` -- outside the card's touch -- on every retry, and the
    builder answered seven near-identical files. A native workspace has no jail,
    so it gets nothing here.
    """
    if not getattr(project, "allow_globs", ()):
        return ""
    module = getattr(chunk, "module", "") or ""
    writable = project.chunk_files(module) if module else list(project.allow_globs)
    ro = project.read_only_tests() if hasattr(project, "read_only_tests") else []
    return WRITABLE_BLOCK.format(
        writable=", ".join(writable) or "(none)",
        read_only=(", including the spec tests " + ", ".join(ro)) if ro else "",
        module=module or "the chunk's module",
    )


def _review_source(project: Project, chunk, validation: StageResult) -> str:
    """Focused source + reference snapshot for `run_review` so >16 KB modules are never `[truncated]`."""
    module = getattr(chunk, "module", "") or ""
    if module and module.endswith(".py") and getattr(project, "root", None):
        target = project.root / module
        if target.is_file():
            try:
                src = target.read_text(encoding="utf-8", errors="replace")
                if len(src.encode("utf-8")) > 16_384:
                    spans = python_symbol_spans(src)
                    if spans:
                        focus = _prioritized_focus_symbols(
                            spans,
                            primary_queries=[
                                validation.detail or "",
                                f"{getattr(chunk, 'name', '')}\n{getattr(chunk, 'spec', '')}\n{getattr(chunk, 'acceptance', '')}",
                            ],
                            max_symbols=10,
                        )
                        focused = f"\n--- {module} (focused) ---\n" + render_focused_patch_context(src, spans, focus)
                        ref_fn = getattr(project, "_reference_text", None)
                        if callable(ref_fn):
                            focused += ref_fn(24_000)
                        return focused
            except OSError:
                pass
    return project.snapshot(max_bytes=32000)


def run_review(
    spec: StageSpec, chunk, project: Project, validation: StageResult,
    log_dir: Path | None = None, contract: Contract | None = None,
    backend: ModelBackend | None = None,
    history: Sequence[str] | None = None,
) -> StageResult:
    contract = contract or DEFAULT_CONTRACT
    template = REVIEW_PASS_PROMPT if validation.ok else REVIEW_FAIL_PROMPT
    retired = "" if validation.ok else format_retired_hypotheses(history, for_reviewer=True)
    result_text = validation.detail[:3000]
    if retired:
        result_text = f"{result_text}\n{retired}"
    fields = dict(
        name=chunk.name, spec=chunk.spec,
        acceptance=chunk.acceptance or "(unspecified)",
        source=_review_source(project, chunk, validation),
        result=result_text,
    )
    if not validation.ok:
        # Run 3: 6 of 12 reviews prescribed "pip install pytest-mock" or "implement
        # proper ECDSA signing" -- correct diagnoses of a real fault, and both
        # forbidden to the builder. The reviewer was never told the rules it was
        # prescribing against.
        fields["rules"] = (contract.rules_text(
            _first_party_names(project), profile_name=project.profile.name
        ) + writable_block(project, chunk))
    prompt = template.format(**fields)
    if project.profile.name != "python":
        prompt = prompt.replace(
            "Python project", f"{project.profile.name.upper()} project", 1
        )
    res = (backend or DEFAULT_BACKEND).call(spec, prompt, log_dir=log_dir)
    if not res.ok:
        return StageResult("review", False, "empty review output", res.seconds, res.model,
                           prompt=prompt, raw=res)
    return StageResult("review", True, res.text[:4000], res.seconds, res.model,
                       payload=res.text, prompt=prompt, raw=res)
