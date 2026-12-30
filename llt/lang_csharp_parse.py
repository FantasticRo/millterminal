"""Pure parsing helpers for C# gate checks."""

import re
from typing import Any


_PLACEHOLDER_RE = re.compile(r"\b(?:TODO|FIXME|PLACEHOLDER)\b", re.IGNORECASE)
_NOT_IMPLEMENTED_RE = re.compile(
    r"\bthrow\s+new\s+(?:System\s*\.\s*)?NotImplementedException\s*\(",
    re.IGNORECASE,
)
_DIAGNOSTIC_RE = re.compile(
    r"^(?P<file>.+?)\((?P<line>\d+),(?P<col>\d+)\):\s*error\s+"
    r"(?P<code>CS\d+):\s*(?P<msg>.*?)(?:\s+\[[^\]]*\])?\s*$",
    re.IGNORECASE,
)
_TEST_SUMMARY_RE = re.compile(
    r"(?:Passed|Failed)!\s*-\s*Failed:\s*(?P<failed>\d+)\s*,\s*"
    r"Passed:\s*(?P<passed>\d+)\s*,\s*Skipped:\s*(?P<skipped>\d+)\s*,\s*"
    r"Total:\s*(?P<total>\d+)",
    re.IGNORECASE,
)


def _scan_csharp(cs_text: str) -> tuple[str, str, list[str]]:
    """Mask C# comments and literals while retaining structural braces."""
    code: list[str] = []
    comments: list[str] = []
    i = 0
    length = len(cs_text)

    def mask(start: int, end: int) -> None:
        code.extend("\n" if char == "\n" else " " for char in cs_text[start:end])

    def consume_regular_string(start: int) -> int:
        pos = start + 1
        while pos < length:
            if cs_text[pos] == "\\" and pos + 1 < length:
                pos += 2
            elif cs_text[pos] == '"':
                pos += 1
                break
            else:
                pos += 1
        mask(start, pos)
        return pos

    def consume_char(start: int) -> int:
        pos = start + 1
        while pos < length:
            if cs_text[pos] == "\\" and pos + 1 < length:
                pos += 2
            elif cs_text[pos] == "'":
                pos += 1
                break
            else:
                pos += 1
        mask(start, pos)
        return pos

    def consume_verbatim_string(start: int, quote_at: int) -> int:
        pos = quote_at + 1
        while pos < length:
            if cs_text[pos] == '"' and pos + 1 < length and cs_text[pos + 1] == '"':
                pos += 2
            elif cs_text[pos] == '"':
                pos += 1
                break
            else:
                pos += 1
        mask(start, pos)
        return pos

    def consume_interpolated_string(
        start: int, quote_at: int, verbatim: bool
    ) -> int:
        mask(start, quote_at + 1)
        pos = quote_at + 1
        hole_depth = 0
        while pos < length:
            ch = cs_text[pos]
            if hole_depth:
                if ch == "/" and pos + 1 < length and cs_text[pos + 1] in "/*":
                    if cs_text[pos + 1] == "/":
                        end = cs_text.find("\n", pos + 2)
                        if end == -1:
                            end = length
                        comments.append(cs_text[pos + 2 : end])
                    else:
                        end = cs_text.find("*/", pos + 2)
                        if end == -1:
                            comments.append(cs_text[pos + 2 :])
                            end = length
                        else:
                            comments.append(cs_text[pos + 2 : end])
                            end += 2
                    mask(pos, end)
                    pos = end
                    continue
                if ch == "'":
                    pos = consume_char(pos)
                    continue
                if ch == '"':
                    mask(pos, pos + 1)
                    return pos + 1
                if ch == "@" and pos + 1 < length and cs_text[pos + 1] == '"':
                    pos = consume_verbatim_string(pos, pos + 1)
                    continue
                if ch == "{":
                    code.append(ch)
                    hole_depth += 1
                elif ch == "}":
                    code.append(ch)
                    hole_depth -= 1
                else:
                    mask(pos, pos + 1)
                pos += 1
                continue

            if ch == '"':
                if verbatim and pos + 1 < length and cs_text[pos + 1] == '"':
                    mask(pos, pos + 2)
                    pos += 2
                else:
                    mask(pos, pos + 1)
                    return pos + 1
            elif not verbatim and ch == "\\" and pos + 1 < length:
                mask(pos, pos + 2)
                pos += 2
            elif ch in "{}" and pos + 1 < length and cs_text[pos + 1] == ch:
                mask(pos, pos + 2)
                pos += 2
            elif ch in "{}":
                code.append(ch)
                if ch == "{":
                    hole_depth = 1
                pos += 1
            else:
                mask(pos, pos + 1)
                pos += 1
        return pos

    while i < length:
        ch = cs_text[i]
        nxt = cs_text[i + 1] if i + 1 < length else ""

        if ch == "/" and nxt == "/":
            end = cs_text.find("\n", i + 2)
            if end == -1:
                end = length
            comments.append(cs_text[i + 2 : end])
            mask(i, end)
            i = end
            continue

        if ch == "/" and nxt == "*":
            close = cs_text.find("*/", i + 2)
            if close == -1:
                end = length
                comments.append(cs_text[i + 2 :])
            else:
                end = close + 2
                comments.append(cs_text[i + 2 : close])
            mask(i, end)
            i = end
            continue

        if cs_text.startswith('@$"', i) or cs_text.startswith('$@"', i):
            i = consume_interpolated_string(i, i + 2, True)
            continue
        if cs_text.startswith('$"', i):
            i = consume_interpolated_string(i, i + 1, False)
            continue
        if cs_text.startswith('@"', i):
            i = consume_verbatim_string(i, i + 1)
            continue

        if ch == '"':
            quote_count = 1
            while i + quote_count < length and cs_text[i + quote_count] == '"':
                quote_count += 1
            if quote_count >= 3:
                pos = i + quote_count
                while pos < length:
                    if cs_text[pos] == '"':
                        closing_count = 1
                        while (
                            pos + closing_count < length
                            and cs_text[pos + closing_count] == '"'
                        ):
                            closing_count += 1
                        if closing_count >= quote_count:
                            pos += quote_count
                            break
                        pos += closing_count
                    else:
                        pos += 1
                mask(i, pos)
                i = pos
            else:
                i = consume_regular_string(i)
            continue

        if ch == "'":
            i = consume_char(i)
            continue

        code.append(ch)
        i += 1

    return "".join(code), "\n".join(comments), comments


def check_csharp_structure(
    cs_text: str, allow_not_implemented: bool = False
) -> list[str]:
    """Check simple structural and stub markers without invoking a compiler."""
    code, comment_text, _ = _scan_csharp(cs_text)
    errors: list[str] = []

    if _PLACEHOLDER_RE.search(comment_text):
        errors.append("placeholder comment (TODO/FIXME/PLACEHOLDER) found in C# source")
    if not allow_not_implemented and _NOT_IMPLEMENTED_RE.search(code):
        errors.append("NotImplementedException stub found in C# source")

    depth = 0
    unmatched_close = False
    for ch in code:
        if ch == "{":
            depth += 1
        elif ch == "}":
            if depth == 0:
                unmatched_close = True
            else:
                depth -= 1

    if unmatched_close:
        errors.append("unmatched closing brace '}' in C# source")
    elif depth:
        errors.append(f"unclosed C# brace(s): {depth} remaining")
    return errors


def parse_dotnet_diagnostics(output: str) -> list[dict[str, Any]]:
    """Extract compiler errors from ``dotnet`` output."""
    diagnostics: list[dict[str, Any]] = []
    for raw_line in output.splitlines():
        match = _DIAGNOSTIC_RE.match(raw_line.strip())
        if not match:
            continue
        diagnostics.append(
            {
                "file": match.group("file").replace("\\", "/"),
                "line": int(match.group("line")),
                "col": int(match.group("col")),
                "code": match.group("code").upper(),
                "msg": match.group("msg").strip(),
            }
        )
    return diagnostics


def parse_dotnet_test_output(output: str) -> dict[str, Any]:
    """Parse the final successful or failed dotnet test summary."""
    summary = None
    for raw_line in output.splitlines():
        match = _TEST_SUMMARY_RE.search(raw_line)
        if match:
            summary = match

    if summary is None:
        return {"collected": 0, "passed": 0, "failed": 0, "skipped": 0}
    return {
        "collected": int(summary.group("total")),
        "passed": int(summary.group("passed")),
        "failed": int(summary.group("failed")),
        "skipped": int(summary.group("skipped")),
    }
