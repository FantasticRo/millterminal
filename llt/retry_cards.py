"""Signature-triggered corrective micro-cards and retired-hypothesis helpers.

Pure string functions with zero I/O or model calls:
1. ``select_retry_micro_card`` matches a failure/output signature to a compact
   (~40-80 token) corrective reminder injected ONLY into the retry prompt tail
   so attempt-1 prompts stay completely untouched and KV-cache prefixes stay
   byte-identical.
2. ``format_retired_hypotheses`` formats prior failed review diagnoses so both
   the reviewer (`chunkdiag`) and the builder (`codegen`) retire dead root-cause
   hypotheses instead of re-proposing them across attempts.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

_TOOL_LEAK_RE = re.compile(
    r"<tool_call>|<arg_key>|<arg_value>|<system_warning>",
    re.IGNORECASE,
)
_UNKNOWN_TARGET_RE = re.compile(r"unknown patch target:\s*([^\r\n]+)", re.IGNORECASE)
_NOOP_PATCH_RE = re.compile(
    r"is a no-op \(identical search and replace\)|patch produced no change",
    re.IGNORECASE,
)
_NOT_FOUND_PATCH_RE = re.compile(r"SEARCH block #\d+ not found in source", re.IGNORECASE)
_DUP_DEF_RE = re.compile(r"duplicate top-level definitions:\s*([^\r\n]+)", re.IGNORECASE)
_TAINT_RETURN_RE = re.compile(
    r"a secret is being returned|returns a value built from (?:a |the )?secret parameter",
    re.IGNORECASE,
)
_NETFX_CS0117_RE = re.compile(
    r"error CS0117:[^\r\n]*(?:GetRelativePath|Split|HashCode|String\.Join)",
    re.IGNORECASE,
)
_SPLICE_INVALID_RE = re.compile(r"refused write: new_src is syntactically invalid", re.IGNORECASE)
_HYPOTHESIS_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*|\d+[.)]\s*)?(?:\*{0,2})(?:chosen\s+hypothesis|root\s+cause|selected\s+hypothesis)(?:\*{0,2})\s*:\s*(.+)$",
    re.IGNORECASE | re.MULTILINE,
)


def extract_primary_hypothesis(review_text: str) -> str:
    """Pull a concise one-line summary of a review's chosen root-cause hypothesis."""
    raw = (review_text or "").strip()
    if not raw:
        return ""
    m = _HYPOTHESIS_LINE_RE.search(raw)
    if m:
        line = " ".join(m.group(1).strip().split())
        if line:
            return line[:260]
    first = next((" ".join(ln.strip().split()) for ln in raw.splitlines() if ln.strip()), "")
    return first[:260]


def format_retired_hypotheses(history: Sequence[str] | None, *, for_reviewer: bool = False) -> str:
    """Format prior failed diagnoses as retired hypotheses that must not be repeated."""
    if not history:
        return ""
    cleaned: list[str] = []
    seen: set[str] = set()
    for entry in history:
        summary = extract_primary_hypothesis(entry)
        if not summary:
            continue
        norm = summary.lower()
        if norm not in seen:
            seen.add(norm)
            cleaned.append(summary)
    if not cleaned:
        return ""
    bullets = "\n".join(f"  {i}. [RETIRED] {item}" for i, item in enumerate(cleaned, 1))
    if for_reviewer:
        return (
            "\nRETIRED HYPOTHESES (tested on earlier attempts and FAILED validation -- "
            "do NOT diagnose these same causes again; form 2 distinct alternative "
            "hypotheses and select a new root cause):\n"
            f"{bullets}\n"
        )
    return (
        "\nALREADY TRIED AND RETIRED (these diagnoses did NOT fix the failure -- "
        "do not repeat them):\n"
        f"{bullets}\n"
    )


def select_retry_micro_card(
    failure: str,
    *,
    mode: str = "whole",
    module: str = "",
) -> str:
    """Return a short corrective micro-card for a matched retry error class, or ``""``.

    ``mode`` is ``"patch"``, ``"splice"``, or ``"whole"``. Returns ``""`` when
    ``failure`` is empty or no known trap signature fires, keeping clean attempts
    and ordinary test failures completely unbloated.
    """
    text = (failure or "").strip()
    if not text:
        return ""

    mod_label = module or "the target module"

    if _TOOL_LEAK_RE.search(text):
        return (
            "RETRY TRAP FIX (NO TOOL CALLS): There is NO shell or tool executor here. "
            "Never emit `<tool_call>`, bash commands, or prose. Emit ONLY the requested code format directly."
        )

    m_unk = _UNKNOWN_TARGET_RE.search(text)
    if m_unk:
        bad = m_unk.group(1).strip()[:80]
        return (
            f"RETRY TRAP FIX (PATCH FORMAT): Legacy target `{bad}` is not a valid symbol span "
            "(never write literal `<qualname>` or target module constants with `REPLACE:`). "
            "Use ONLY `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` blocks with 2-4 exact lines from the file."
        )

    if _NOOP_PATCH_RE.search(text):
        return (
            "RETRY TRAP FIX (NO-OP PATCH): Your previous SEARCH and REPLACE blocks were identical. "
            "Every `<<<<<<< SEARCH` block MUST have different code after `=======` that fixes the failing assertion, "
            "and omit unchanged blocks completely."
        )

    if _NOT_FOUND_PATCH_RE.search(text):
        return (
            f"RETRY TRAP FIX (SEARCH MISMATCH): Copy the `<<<<<<< SEARCH` lines character-for-character "
            f"from THE MODULE AS IT STANDS above for `{mod_label}` (without line-number `12| ` prefixes), "
            "including 2-4 unchanged context lines."
        )

    m_dup = _DUP_DEF_RE.search(text)
    if m_dup:
        dups = m_dup.group(1).strip()[:80]
        return (
            f"RETRY TRAP FIX (DUPLICATE DEF): Your patch created duplicate top-level definition(s) ({dups}). "
            "Include the existing `def`/`class` signature inside `<<<<<<< SEARCH` so you replace it in place instead of appending a second copy."
        )

    if mode == "patch" and text.startswith("model produced no === FILE: === sections"):
        return (
            "RETRY TRAP FIX (MALFORMED PATCH DELIMITER): One of your patch markers was garbled "
            "(for example `====>>>>>>> REPLACE`). Use exact standalone lines: `<<<<<<< SEARCH`, `=======`, and `>>>>>>> REPLACE`."
        )

    if _SPLICE_INVALID_RE.search(text) or (
        mode == "splice" and ("SyntaxError" in text or "```" in text or "<tool_call>" in text)
    ):
        return (
            "RETRY TRAP FIX (SPLICE FORMAT): Output ONLY plain valid source code for the requested function(s). "
            "Do NOT include markdown ``` fences, `=== FILE ===` headers, prose explanations, or surrounding file imports."
        )

    if _TAINT_RETURN_RE.search(text):
        return (
            "RETRY TRAP FIX (SECRET TAINT GATE): Never return a secret parameter, slice, or string interpolation directly, "
            "and do not wrap it in grouping parentheses like `return (password)`. Pass it ONLY inside a constructor or function call argument."
        )

    if _NETFX_CS0117_RE.search(text):
        return (
            "RETRY TRAP FIX (.NET FRAMEWORK 4.6.2/4.8): Modern .NET Core APIs like `Path.GetRelativePath`, `HashCode`, "
            "or `string.Split(string)` overloads do not exist in net462/net48. Use `Uri.MakeRelativeUri` or classic `char[]` overloads."
        )

    return ""
