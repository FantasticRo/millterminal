"""Pure brace-based symbol span extractor for C# and JS (stdlib ``re`` only)."""
import bisect
import re

_CONTROL = frozenset({
    "if", "for", "foreach", "while", "switch", "catch", "using", "lock",
    "else", "try", "finally", "do", "return",
})
_TYPE_RE = re.compile(r"\b(?:record\s+(?:struct|class)|class|struct|record|interface)\s+(\w+)")
_ATTR_ONLY_RE = re.compile(r"^[ \t]*\[[^\]]+\][ \t]*$")
_ATTR_INLINE_RE = re.compile(r"\[[^\[\]]*\]")
_CS_METHOD_RE = re.compile(r"(\w+)\s*(?:<[^()]*>)?\s*\(")
_JS_FUNC_RE = re.compile(r"(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)\s*\(")
_JS_ARROW_RE = re.compile(
    r"(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^()]*\)|\w+)\s*=>\s*$")
_JS_CLASS_RE = re.compile(r"\bclass\s+(\w+)")
_JS_METHOD_RE = re.compile(
    r"^\s*(?:(?:async|static|get|set)\s+)*\*?\s*(#?\w+)\s*\([^{}]*\)\s*$")


def _blank(text: str) -> str:
    return "".join(c if c == "\n" else " " for c in text)


def mask_brace_comments_and_strings(source: str, is_csharp: bool = True) -> str:
    if not source:
        return ""
    out = []
    i, n = 0, len(source)
    while i < n:
        c = source[i]
        two = source[i:i + 2]
        if two == "//":
            j = source.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif two == "/*":
            j = source.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(_blank(source[i:j]))
            i = j
        elif is_csharp and two == '@"':
            j = i + 2
            while j < n:
                if source[j] == '"':
                    if source[j + 1:j + 2] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(_blank(source[i:j]))
            i = j
        elif c == "`" and not is_csharp:
            j = i + 1
            while j < n and source[j] != "`":
                j += 2 if source[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(_blank(source[i:j]))
            i = j
        elif c in "\"'":
            j = i + 1
            while j < n and source[j] != c and source[j] != "\n":
                j += 2 if source[j] == "\\" else 1
            if j < n and source[j] == c:
                j += 1
            j = min(j, n)
            out.append(_blank(source[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def brace_symbol_spans(source: str, profile_name: str = "csharp") -> dict:
    if not source:
        return {}
    csharp = (profile_name or "csharp").lower() == "csharp"
    masked = mask_brace_comments_and_strings(source, is_csharp=csharp)
    lines = masked.split("\n")
    nl = [m.start() for m in re.finditer("\n", masked)]

    def line_of(idx: int) -> int:
        return bisect.bisect_left(nl, idx) + 1

    def decl_line(header_start: int, header: str) -> int:
        """Line of the first non-attribute, non-blank text in the header."""
        k = 0
        while k < len(header):
            if header[k].isspace():
                k += 1
                continue
            if header[k] == "[":
                m = _ATTR_INLINE_RE.match(header, k)
                if m:
                    k = m.end()
                    continue
            break
        return line_of(header_start + k)

    spans = {}
    stack = []  # [kind, qualname, start_ln]
    boundary = -1
    for i, ch in enumerate(masked):
        if ch == "{":
            header = masked[boundary + 1:i]
            boundary = i
            hstart = i - len(header)
            kind, qual, start = "other", None, None
            types = [e[1] for e in stack if e[0] == "type"]
            top = stack[-1] if stack else None
            clean = _ATTR_INLINE_RE.sub(lambda m: " " * len(m.group()), header)
            if csharp:
                tm = _TYPE_RE.search(clean)
                if tm and (top is None or top[0] in ("type", "other")):
                    kind = "type"
                    qual = (types[-1] + "." if types else "") + tm.group(1)
                    start = decl_line(hstart, header)
                elif top is not None and top[0] == "type":
                    mm = _CS_METHOD_RE.search(clean)
                    if mm and mm.group(1) not in _CONTROL:
                        prefix = clean[:mm.start()]
                        if "=" not in prefix and not re.search(r"\bnew\b", prefix):
                            kind = "member"
                            qual = top[1] + "." + mm.group(1)
                            start = decl_line(hstart, header)
                if start is not None:
                    while start > 1 and _ATTR_ONLY_RE.match(lines[start - 2]):
                        start -= 1
            else:
                if top is None:
                    fm = _JS_FUNC_RE.search(clean)
                    am = _JS_ARROW_RE.search(clean)
                    cm = _JS_CLASS_RE.search(clean)
                    for m, k in ((fm, "member"), (am, "member"), (cm, "type")):
                        if m:
                            kind, qual = k, m.group(1)
                            start = line_of(hstart + m.start())
                            break
                elif top[0] == "type":
                    mm = _JS_METHOD_RE.match(clean)
                    nstart = hstart + mm.start(1) if mm else 0
                    line_head = masked[masked.rfind("\n", 0, nstart) + 1:nstart] if mm else "x"
                    if mm and mm.group(1) not in _CONTROL and not line_head.strip():
                        kind = "member"
                        qual = top[1] + "." + mm.group(1)
                        start = line_of(nstart)
            stack.append([kind, qual, start])
        elif ch == "}":
            if not stack:
                return {}
            kind, qual, start = stack.pop()
            boundary = i
            if qual is not None and qual not in spans:
                spans[qual] = [start, line_of(i)]
        elif ch == ";":
            boundary = i
    if stack:
        return {}
    return spans
