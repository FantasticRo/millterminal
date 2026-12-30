"""Pure patch-operation parser, Python symbol spans and line applicator."""
import ast
import re
import textwrap

_HEADER = re.compile(
    r"^[ \t]*(?:#+[ \t]*|//[ \t]*)?===\s*(REPLACE_IMPORTS|REPLACE|ADD_AFTER|ADD_IMPORT)"
    r"(?:(?:\s*:\s*|\s+)([^=\r\n]+?))?\s*===[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
_TOOL_HEADER = re.compile(
    r"^[ \t]*<tool_call>[ \t]*(?:===[ \t]*)?(REPLACE_IMPORTS|REPLACE|ADD_AFTER|ADD_IMPORT)"
    r"(?:(?:[ \t]*:[ \t]*|[ \t]+)([^=\r\n]*?))?[ \t]*(?:===)?[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
_END = re.compile(
    r"^[ \t]*(?:(?:#+[ \t]*|//[ \t]*)?===\s*END\s*===|</tool_call>)[ \t]*$", re.MULTILINE
)
_FENCE = re.compile(r"\A```[^\n]*\n(.*?)\n?```\Z", re.DOTALL)
_SUPPORTED = {"REPLACE", "ADD_AFTER", "ADD_IMPORT", "REPLACE_IMPORTS"}
_PLACEHOLDERS = {"<qualname>", "qualname", "<symbol>", "<name>"}
_DEF_START = re.compile(r"(?:def|async\s+def|class)\b|@")


def _headers(text):
    found = list(_HEADER.finditer(text)) + list(_TOOL_HEADER.finditer(text))
    found.sort(key=lambda m: m.start())
    return found


def _peel(text):
    m = _FENCE.match(text.strip())
    return m.group(1) if m else None


def parse_patch_ops(text: str) -> list[dict]:
    text = text or ""
    inner = _peel(text)
    if inner is not None and _headers(inner):
        text = inner
    headers = _headers(text)
    ops = []
    for i, m in enumerate(headers):
        stop = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        segment = text[m.end():stop]
        end = _END.search(segment)
        if end:
            segment = segment[:end.start()]
        cleaned = segment.strip("\r\n")
        peeled = _peel(cleaned)
        if peeled is not None:
            cleaned = peeled.strip("\r\n")
        op = m.group(1).upper()
        target = (m.group(2) or "").strip().strip("`\"'").strip()
        if op == "REPLACE_IMPORTS" and not target:
            target = "imports"
        if target.lower() in _PLACEHOLDERS:
            continue
        if target and cleaned.strip():
            ops.append({"op": op, "target": target, "body": cleaned + "\n"})
    return ops


def _start(node):
    return min([node.lineno] + [d.lineno for d in node.decorator_list])


def python_symbol_spans(source: str, include_assignments: bool = True) -> dict[str, list[int]]:
    if not (source or "").strip():
        return {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    funcs = (ast.FunctionDef, ast.AsyncFunctionDef)
    spans = {}
    assigns = {}
    for node in tree.body:
        if isinstance(node, funcs):
            spans[node.name] = [_start(node), node.end_lineno]
        elif isinstance(node, ast.ClassDef):
            spans[node.name] = [_start(node), node.end_lineno]
            for sub in node.body:
                if isinstance(sub, funcs):
                    spans[f"{node.name}.{sub.name}"] = [_start(sub), sub.end_lineno]
        elif include_assignments:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            for t in targets:
                if isinstance(t, ast.Name) and t.id != "__all__":
                    assigns[t.id] = [node.lineno, node.end_lineno]
    for name, span in assigns.items():
        spans.setdefault(name, span)
    return spans


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _reindent(body, target_indent):
    body_lines = body.strip("\n").splitlines()
    firsts = [ln for ln in body_lines if ln.strip()]
    base = _indent(firsts[0]) if firsts else 0
    out = []
    for ln in body_lines:
        if not ln.strip():
            out.append("")
        else:
            out.append(" " * max(0, target_indent + (_indent(ln) - base)) + ln.lstrip(" "))
    return out


def _import_line(source):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 0
    last = 0
    for i, node in enumerate(tree.body):
        is_doc = (
            i == 0
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        )
        if is_doc or isinstance(node, (ast.Import, ast.ImportFrom)):
            last = node.end_lineno
        else:
            break
    return last


def _import_region(source):
    """Return (first_line, last_line) of the contiguous top-level imports.

    When there are none, returns (n + 1, n) where n is the line after any docstring.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    first = last = 0
    for i, node in enumerate(tree.body):
        is_doc = (
            i == 0
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        )
        if is_doc:
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            first = first or node.lineno
            last = node.end_lineno
        else:
            break
    if not first:
        at = _import_line(source)
        return at + 1, at
    return first, last


def _heal_body_only(lines, start, end, body):
    """Prefix the original decorators and signature when a REPLACE gave only a body."""
    first = next(
        (ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")),
        "",
    )
    if not first or _DEF_START.match(first):
        return None
    try:
        tree = ast.parse(textwrap.dedent("\n".join(lines[start - 1:end])))
    except SyntaxError:
        return None
    if len(tree.body) != 1 or not isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    fn = tree.body[0]
    body_start = min([fn.body[0].lineno] + [d.lineno for d in getattr(fn.body[0], 'decorator_list', [])])
    if fn.body[0].lineno <= 1 or body_start <= 1:
        return None
    header = lines[start - 1:start - 1 + body_start - 1]
    return header + _reindent(body, _indent(lines[start - 1]) + 4)


def apply_patch_ops(source: str, ops: list[dict], spans: dict[str, list[int]],
                    allow_append_new: bool = False) -> str:
    if not ops:
        raise ValueError("no patch operations supplied")
    lines = source.splitlines()
    edits = []
    imports = []
    appends = []
    replaced = set()
    import_replace = None
    for item in ops:
        if not isinstance(item, dict):
            raise ValueError("patch operation must be a dict")
        op = item.get("op")
        target = item.get("target")
        body = item.get("body") or ""
        if not body.strip():
            raise ValueError(f"empty patch body for {op}")
        if op not in _SUPPORTED:
            raise ValueError(f"unsupported patch op: {op}")
        if op == "ADD_IMPORT":
            imports.extend(ln for ln in body.splitlines() if ln.strip())
            continue
        if op == "REPLACE_IMPORTS":
            if import_replace is not None:
                raise ValueError("duplicate REPLACE_IMPORTS")
            import_replace = body
            continue
        if target not in spans:
            first = next((ln for ln in body.splitlines() if ln.strip()), "").strip()
            if allow_append_new and op == "REPLACE" and _DEF_START.match(first):
                cls = target.rsplit(".", 1)[0] if isinstance(target, str) and "." in target else None
                if cls in spans:
                    cs, ce = spans[cls]
                    if cs < 1 or ce < cs or ce > len(lines):
                        raise ValueError(f"invalid span for target: {cls}")
                    edits.append((ce, True, cs, ce, "APPEND", body, _indent(lines[cs - 1]) + 4))
                else:
                    appends.append(body)
                continue
            raise ValueError(f"unknown patch target: {target}")
        start, end = spans[target]
        if start < 1 or end < start or end > len(lines):
            raise ValueError(f"invalid span for target: {target}")
        if op == "REPLACE":
            if target in replaced:
                raise ValueError(f"duplicate REPLACE for target: {target}")
            replaced.add(target)
        edits.append((end if op == "ADD_AFTER" else start, op == "ADD_AFTER", start, end, op, body,
                      None))
    edits.sort(key=lambda e: (e[0], e[1]), reverse=True)
    insert_at = _import_line(source) if imports else 0
    for _, _, start, end, op, body, indent in edits:
        if op == "REPLACE":
            new = _heal_body_only(lines, start, end, body)
            if new is None:
                new = _reindent(body, _indent(lines[start - 1]))
            lines[start - 1:end] = new
        elif op == "APPEND":
            lines[end:end] = [""] + _reindent(body, indent)
        else:
            lines[end:end] = [""] + _reindent(body, _indent(lines[start - 1]))
    for body in appends:
        while lines and not lines[-1].strip():
            lines.pop()
        lines.extend(["", ""] + _reindent(body, 0))
    if import_replace is not None:
        region = _import_region(source)
        if region is None:
            raise ValueError("cannot locate imports in unparseable source")
        first, last = region
        new = _reindent(import_replace, 0)
        have = {ln.strip() for ln in new}
        for ln in imports:
            if ln.strip() not in have:
                have.add(ln.strip())
                new.append(ln.strip())
        if first > last and last:
            new = [""] + new
        lines[first - 1:last] = new
    elif imports:
        existing = {ln.strip() for ln in lines}
        fresh = []
        for ln in imports:
            if ln.strip() not in existing and ln.strip() not in {f.strip() for f in fresh}:
                fresh.append(ln)
        lines[insert_at:insert_at] = fresh
    return "\n".join(lines).rstrip("\n") + "\n"
