"""Pure structural helpers for web build validation."""

import re
from html.parser import HTMLParser
from typing import Any


class _StructureParser(HTMLParser):
    """Track the balance of tags whose contents contain web source."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.stack.append(tag)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        # A self-closing tracked tag is balanced without adding it to the stack.
        self.balanced = tag in {"script", "style"}

    def handle_endtag(self, tag: str) -> None:
        if tag not in {"script", "style"}:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unmatched </{tag}> tag")
            return
        self.stack.pop()


class _InlineScriptParser(HTMLParser):
    """Collect data contained by non-empty script elements."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[str] = []
        self._parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and self._parts is None:
            self._parts = []

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        # Self-closing script elements contain no inline body to collect.
        self.self_closing_tag = tag

    def handle_data(self, data: str) -> None:
        if self._parts is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "script" or self._parts is None:
            return
        body = "".join(self._parts).strip()
        if body:
            self.scripts.append(body)
        self._parts = None


def check_html_structure(html_text: str) -> list[str]:
    """Report unbalanced script and style tags in *html_text*."""
    parser = _StructureParser()
    parser.feed(html_text)
    parser.close()
    errors = list(parser.errors)
    errors.extend(f"unclosed <{tag}> tag" for tag in parser.stack)
    return errors


def extract_inline_scripts(html_text: str) -> list[str]:
    """Return stripped, non-blank inline script bodies from *html_text*."""
    parser = _InlineScriptParser()
    parser.feed(html_text)
    parser.close()
    return parser.scripts


def check_css_braces(css_text: str) -> list[str]:
    """Report structural brace and block-comment errors in CSS source."""
    depth = 0
    saw_open = False
    in_comment = False
    quote = ""
    escaped = False
    index = 0

    while index < len(css_text):
        char = css_text[index]
        following = css_text[index + 1] if index + 1 < len(css_text) else ""

        if in_comment:
            if char == "*" and following == "/":
                in_comment = False
                index += 2
                continue
            index += 1
            continue

        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            index += 1
            continue

        if char == "/" and following == "*":
            in_comment = True
            index += 2
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            continue
        if char == "{":
            depth += 1
            saw_open = True
        elif char == "}":
            if depth == 0:
                return ["unmatched closing brace '}' in CSS"]
            depth -= 1
        index += 1

    if in_comment:
        return ["unclosed CSS comment '/*'"]
    if depth:
        return [f"unclosed CSS brace(s): {depth} remaining"]
    if not saw_open:
        return ["CSS contains no rule blocks"]
    return []


def find_empty_js_functions(js_text: str) -> list[str]:
    """Find deliberately empty named functions and arrow-function bodies."""
    pattern = re.compile(
        r"(?:\bfunction\s+[A-Za-z_$][\w$]*\s*\([^)]*\)\s*\{\s*\}|=>\s*\{\s*\})"
    )
    return [match.group(0) for match in pattern.finditer(js_text)]


def parse_node_test_output(output: str) -> dict[str, Any]:
    """Extract the final Node TAP totals and blamed JavaScript paths."""
    totals = {"tests": 0, "pass": 0, "fail": 0, "skipped": 0}
    for match in re.finditer(
        r"^\s*#\s+(tests|pass|fail|skipped)\s+(\d+)\s*$", output, re.MULTILINE
    ):
        totals[match.group(1)] = int(match.group(2))

    blamed: set[str] = set()
    path_pattern = re.compile(
        r"(?<![\w])(?P<path>[^\s()]+?\.(?:mjs|js)):\d+(?::\d+)?"
    )
    for match in path_pattern.finditer(output):
        path = match.group("path").replace("\\", "/")
        if path.startswith("file:///"):
            path = path[8:]
        blamed.add(path)

    return {
        "collected": totals["tests"],
        "passed": totals["pass"],
        "failed": totals["fail"],
        "skipped": totals["skipped"],
        "blamed": sorted(blamed),
    }
