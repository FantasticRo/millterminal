"""Pure SEARCH/REPLACE surgical patch parser and whitespace-tolerant applicator."""
from __future__ import annotations

import re


_SR_BLOCK_RE = re.compile(
    r"^[ \t]*<{5,9}[ \t]*SEARCH[^\r\n]*\r?\n"
    r"(.*?)\r?\n"
    r"^[ \t]*={5,9}[ \t]*(?:REPLACE)?[^\r\n]*\r?\n"
    r"(.*?)\r?\n"
    r"^[ \t]*={0,6}>{5,9}[ \t]*REPLACE[^\r\n]*$",
    re.MULTILINE | re.DOTALL,
)
_LINE_NUM_PREFIX_RE = re.compile(r"^[ \t]{0,6}\d+\| ?")


def _strip_line_numbers(block: str) -> str:
    lines = block.splitlines()
    if not lines:
        return block
    non_empty = [ln for ln in lines if ln.strip()]
    if non_empty and all(_LINE_NUM_PREFIX_RE.match(ln) for ln in non_empty):
        return "\n".join(_LINE_NUM_PREFIX_RE.sub("", ln, count=1) for ln in lines)
    return block


def parse_search_replace(text: str) -> list[dict[str, str]]:
    """Extract `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` blocks."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    out: list[dict[str, str]] = []
    for m in _SR_BLOCK_RE.finditer(raw):
        search = _strip_line_numbers(m.group(1))
        replace = _strip_line_numbers(m.group(2))
        if search.strip() or replace.strip():
            out.append({"search": search, "replace": replace})
    return out


def _indent_width(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _match_fuzzy_lines(src_lines: list[str], search_lines: list[str]) -> tuple[int, int, int] | None:
    """Return `(start_idx, end_idx, indent_delta)` if `search_lines` uniquely matches by rstrip/strip."""
    n = len(search_lines)
    if n == 0 or n > len(src_lines):
        return None

    # Pass 1: exact modulo trailing whitespace
    s_rstrip = [ln.rstrip() for ln in search_lines]
    hits_rstrip = [
        i for i in range(len(src_lines) - n + 1)
        if [ln.rstrip() for ln in src_lines[i : i + n]] == s_rstrip
    ]
    if len(hits_rstrip) == 1:
        idx = hits_rstrip[0]
        return (idx, idx + n, 0)

    # Pass 2: relative-indentation match (when model shifted whole block by +-4 spaces)
    s_stripped = [ln.strip() for ln in search_lines]
    if not any(s_stripped):
        return None
    hits_strip: list[tuple[int, int]] = []
    first_nonempty = next(k for k, ln in enumerate(search_lines) if ln.strip())
    search_base = _indent_width(search_lines[first_nonempty])

    for i in range(len(src_lines) - n + 1):
        window = src_lines[i : i + n]
        if [ln.strip() for ln in window] != s_stripped:
            continue
        src_base = _indent_width(window[first_nonempty])
        delta = src_base - search_base
        # Verify relative indentation inside the block stays consistent
        consistent = True
        for w_ln, q_ln in zip(window, search_lines):
            if w_ln.strip() and (_indent_width(w_ln) - _indent_width(q_ln)) != delta:
                consistent = False
                break
        if consistent:
            hits_strip.append((i, delta))

    if len(hits_strip) == 1:
        idx, delta = hits_strip[0]
        return (idx, idx + n, delta)
    return None


def _shift_indent(lines: list[str], delta: int) -> list[str]:
    if delta == 0:
        return lines
    out: list[str] = []
    for ln in lines:
        if not ln.strip():
            out.append("")
        elif delta > 0:
            out.append((" " * delta) + ln)
        else:
            drop = min(-delta, _indent_width(ln))
            out.append(ln[drop:])
    return out


def apply_search_replace_partial(
    source: str, blocks: list[dict[str, str]]
) -> tuple[str, int, list[str]]:
    """Apply matching SEARCH/REPLACE blocks sequentially, recording skipped blocks.

    Returns `(updated_source, applied_count, skipped_reasons)`. Raises ValueError
    only when `blocks` is empty or zero blocks could be applied.
    """
    if not blocks:
        raise ValueError("no SEARCH/REPLACE blocks supplied")
    cur = (source or "").replace("\r\n", "\n").replace("\r", "\n")
    applied = 0
    skipped: list[str] = []
    for idx, b in enumerate(blocks, 1):
        search = b.get("search", "")
        replace = b.get("replace", "")
        if search.strip() == replace.strip():
            skipped.append(f"SEARCH block #{idx} is a no-op (identical search and replace)")
            continue
        if not search.strip():
            skipped.append(f"empty SEARCH block #{idx}")
            continue
        if search in cur:
            cur = cur.replace(search, replace, 1)
            applied += 1
            continue

        src_lines = cur.splitlines()
        search_lines = search.splitlines()
        rep_lines = replace.splitlines()
        fuzzy = _match_fuzzy_lines(src_lines, search_lines)
        if fuzzy is None:
            first_ln = next((ln.strip() for ln in search_lines if ln.strip()), "")[:80]
            skipped.append(f"SEARCH block #{idx} not found in source: {first_ln!r}")
            continue
        start_i, end_i, delta = fuzzy
        src_lines[start_i:end_i] = _shift_indent(rep_lines, delta)
        cur = "\n".join(src_lines)
        applied += 1

    if applied == 0:
        if skipped:
            raise ValueError(skipped[0])
        raise ValueError("no SEARCH/REPLACE blocks applied")
    return cur.rstrip("\n") + "\n", applied, skipped


def apply_search_replace(source: str, blocks: list[dict[str, str]]) -> str:
    """Apply parsed SEARCH/REPLACE blocks sequentially; raise ValueError on unmatched block."""
    out, _applied, skipped = apply_search_replace_partial(source, blocks)
    if skipped:
        raise ValueError(skipped[0])
    return out
