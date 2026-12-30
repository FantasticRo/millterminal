"""Call-shielded non-Python return taint detector and stub classifier.

Pure stdlib (re), no I/O, no imports from other llt modules.
"""

import re

_SECRET_RE = re.compile(
    r"\b(?:private[_-]?key|secret|mnemonic|seed[_-]?phrase|passphrase|"
    r"password|api[_-]?key|priv[_-]?key)\b",
    re.IGNORECASE,
)
_RETURN_RE = re.compile(r"\breturn\b(.*)$")
_STUB_MARKER_RE = re.compile(r"\bNotImplemented(?:Exception|Error)\b")
_VALUE_RETURN_RE = re.compile(r"\breturn\b([^;\n]*)")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_SHIELD_PREV_RE = re.compile(r"[A-Za-z0-9_>\]]")


def _read_string(text: str, i: int):
    """Parse a string literal starting at text[i].

    Returns (end_index, holes) or None when text[i] does not open a string.
    """
    n = len(text)
    verbatim = False
    interp = False
    j = i
    while j < n and text[j] in "$@" and j - i < 2:
        if text[j] == "$":
            interp = True
        else:
            verbatim = True
        j += 1
    if j < n and text[j] == "`" and j == i:
        quote = "`"
        interp = True
    elif j < n and text[j] in "\"'":
        quote = text[j]
        if quote == "'" and j != i:
            return None
    else:
        return None
    j += 1
    holes = []
    while j < n:
        c = text[j]
        if quote == "`":
            if c == "\\":
                j += 2
                continue
            if c == "$" and j + 1 < n and text[j + 1] == "{":
                j, hole = _read_hole(text, j + 2)
                holes.append(hole)
                continue
        elif verbatim:
            if c == quote:
                if j + 1 < n and text[j + 1] == quote:
                    j += 2
                    continue
                return j + 1, holes
        else:
            if c == "\\":
                j += 2
                continue
        if c == quote and quote != "`" and not verbatim:
            return j + 1, holes
        if c == quote and quote == "`":
            return j + 1, holes
        if interp and quote != "`" and c == "{":
            if j + 1 < n and text[j + 1] == "{":
                j += 2
                continue
            j, hole = _read_hole(text, j + 1)
            holes.append(hole)
            continue
        j += 1
    return n, holes


def _read_hole(text: str, j: int):
    """Read a hole body starting just after its opening brace."""
    n = len(text)
    depth = 1
    start = j
    while j < n:
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return j + 1, text[start:j]
        j += 1
    return n, text[start:]


def _mask_strings(text: str):
    """Replace string literals with '""'; return (masked, holes)."""
    out = []
    holes = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in "\"'`$@":
            res = _read_string(text, i)
            if res is not None:
                i, h = res
                holes.extend(h)
                out.append('""')
                continue
        out.append(c)
        i += 1
    return "".join(out), holes


def _shield_calls(text: str) -> str:
    """Drop balanced (...) argument lists that follow an identifier-like char."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "(":
            k = len(out) - 1
            while k >= 0 and out[k].isspace():
                k -= 1
            if k >= 0 and _SHIELD_PREV_RE.match(out[k]):
                depth = 0
                j = i
                while j < n:
                    if text[j] == "(":
                        depth += 1
                    elif text[j] == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                if depth == 0:
                    out.append("()")
                    i = j + 1
                    continue
        out.append(c)
        i += 1
    return "".join(out)


def _leaks(expr: str) -> bool:
    masked, holes = _mask_strings(expr)
    if _SECRET_RE.search(_shield_calls(masked)):
        return True
    for hole in holes:
        if _leaks(hole):
            return True
    return False


def scan_nonpython_secret_returns(source: str) -> list:
    """Return 1-based line numbers whose `return` exposes an unshielded secret."""
    if not source:
        return []
    flagged = []
    for lineno, raw_line in enumerate(source.splitlines(), start=1):
        code = raw_line.partition("//")[0]
        m = _RETURN_RE.search(code)
        if m and _leaks(m.group(1)):
            flagged.append(lineno)
    return flagged


def is_unimplemented_stub_source(source: str) -> bool:
    """True when the source holds a NotImplemented marker and no value return."""
    if not source or not _STUB_MARKER_RE.search(source):
        return False
    text = _BLOCK_COMMENT_RE.sub(" ", source)
    text = re.sub(r"//[^\n]*", " ", text)
    text = re.sub(r"#[^\n]*", " ", text)
    for m in _VALUE_RETURN_RE.finditer(text):
        if m.group(1).strip():
            return False
    return True
