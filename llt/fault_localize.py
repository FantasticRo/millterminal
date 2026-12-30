import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SPLIT_RE = re.compile(
    r"^(={3,})[ \t]+(?:short test summary info|warnings summary|\d+ failed)",
    re.MULTILINE,
)

_TEST_HEADER_RE = re.compile(r"^_{3,}[ \t]+(.+?)[ \t]+_{3,}[ \t]*$", re.MULTILINE)

_ASSERTION_RE = re.compile(r"^[E>][ \t]+(.*)$", re.MULTILINE)

_LOCATION_PY_RE = re.compile(
    r"^([^:\s][^:\r\n]*\.(?:py|cs|js|mjs)):(\d+):[ \t]*(.*)$",
    re.MULTILINE,
)

_CS_COMPILER_RE = re.compile(
    r"^([^(\r\n]+\.cs)\((\d+),\d+\):[ \t]*error[ \t]+(CS\d+):[ \t]*(.+)$",
    re.MULTILINE,
)

_XUNIT_FAILED_RE = re.compile(
    r"^[ \t]*Failed[ \t]+([A-Za-z_][\w.]*(?:\([^)\n]*\))?)[ \t]+\[",
    re.MULTILINE,
)

_XUNIT_ASSERTION_RE = re.compile(
    r"^[ \t]*(Expected:.*|Actual:.*|Assert\.[A-Za-z]+\(\) Failure.*)$",
    re.MULTILINE,
)

_WEB_TEST_RE = re.compile(
    r"^not ok[ \t]+\d+[ \t]+-[ \t]+(.+?)(?:[ \t]+#[ \t]+.*)?[ \t]*$",
    re.MULTILINE,
)

_WEB_LOCATION_RE = re.compile(
    r"([A-Za-z0-9_./\\-]+\.(?:js|mjs)):(\d+):\d+",
)

_WEB_ASSERTION_RE = re.compile(
    r"^[ \t]*((?:AssertionError|TypeError|ReferenceError|SyntaxError|Error)[^\n]*|actual:.*|expected:.*)$",
    re.MULTILINE,
)


def _normalize(text: str) -> str:
    return text.replace("\r\n", "\n")


def _format_summary(tests, locations, assertions, context_lines=None) -> str:
    sections = []
    if tests:
        sections.append("Failing tests: " + ", ".join(tests[:5]))
    if locations:
        sections.append("Locations: " + ", ".join(locations[:5]))
    if assertions:
        bullets = "\n".join(f"  - {a}" for a in assertions[:8])
        sections.append("Assertions:\n" + bullets)
    if context_lines:
        setup_lines = [f"  {c}" for c in context_lines[:12]]
        sections.append("Test setup:\n" + "\n".join(setup_lines))
    return "\n".join(sections)


def _cap_text(value: str, cap: int) -> str:
    limit = max(0, int(cap))
    if len(value) > limit:
        return value[:limit]
    return value


def _findall_all(pattern, text):
    return list(pattern.finditer(text))


def extract_failure_focus(detail: str, profile_name: str = "python", cap: int = 1200) -> dict:
    text = _normalize(detail)
    prof = (profile_name or "python").lower()
    lines = text.split("\n")

    split_match = _SPLIT_RE.search(text) if prof not in ("csharp", "web") else None
    if split_match:
        lines = text[: split_match.start()].split("\n")

    body = "\n".join(lines)

    tests = []
    locations = []
    assertions = []
    context_lines = []

    if prof not in ("csharp", "web"):
        header_re = _TEST_HEADER_RE
        assertion_re = _ASSERTION_RE
        location_re = _LOCATION_PY_RE
        setup_re = re.compile(r"^ {4}\S.*$", re.MULTILINE)

        seen = set()
        for m in _findall_all(header_re, body):
            name = m.group(1).strip()
            if name and name not in seen:
                seen.add(name)
                tests.append(name)

        if tests:
            loc_seen = set()
            for m in _findall_all(location_re, body):
                loc = m.group(1).replace("\\", "/") + ":" + m.group(2)
                if loc in loc_seen:
                    continue
                loc_seen.add(loc)
                locations.append(loc)
            for m in _findall_all(assertion_re, body):
                val = m.group(1).strip()
                if val and val not in assertions:
                    assertions.append(val)
            if len(tests) <= 3:
                setup_seen = set()
                for m in _findall_all(setup_re, body):
                    raw = m.group(0)
                    stripped = raw.strip()
                    if not stripped:
                        continue
                    if stripped.startswith("def ") or stripped.startswith("@"):
                        continue
                    if stripped in setup_seen:
                        continue
                    setup_seen.add(stripped)
                    context_lines.append(stripped)
    elif prof == "csharp":
        loc_seen = set()
        for m in _findall_all(_CS_COMPILER_RE, body):
            path = m.group(1).replace("\\", "/")
            line_no = m.group(2)
            loc = f"{path}:{line_no}"
            if loc not in loc_seen:
                loc_seen.add(loc)
                locations.append(loc)
            msg = f"{m.group(3)}: {m.group(4).strip()}"
            if msg not in assertions:
                assertions.append(msg)
        for m in _findall_all(_XUNIT_FAILED_RE, body):
            name = m.group(1)
            if name and name and name not in tests:
                tests.append(name)
        for m in _findall_all(_XUNIT_ASSERTION_RE, body):
            val = m.group(1).strip()
            if val and val not in assertions:
                assertions.append(val)
    else:
        for m in _findall_all(_WEB_TEST_RE, body):
            name = m.group(1).strip()
            if name and name not in tests:
                tests.append(name)
        for m in _findall_all(_WEB_LOCATION_RE, body):
            path = m.group(1)
            line_no = m.group(2)
            normalized_path = path.replace("\\", "/")
            loc = f"{normalized_path}:{line_no}"
            if loc not in locations:
                locations.append(loc)
        for m in _findall_all(_WEB_ASSERTION_RE, body):
            val = m.group(1).strip()
            if val and val not in assertions:
                assertions.append(val)

    actionable = bool((tests and assertions) or (prof == "csharp" and locations and assertions))

    summary = _format_summary(tests, locations, assertions, context_lines)
    summary = _cap_text(summary, cap)

    return {
        "tests": tests,
        "locations": locations,
        "assertions": assertions,
        "summary": summary,
        "actionable": actionable,
    }
