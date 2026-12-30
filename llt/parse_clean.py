import re


_PLACEHOLDER_RE = re.compile(
    r"^\s*<complete\s+[^>]{0,120}\bsource[^>]{0,120}>\s*$",
    re.IGNORECASE,
)
_LEADING_FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_+.-]*[ \t]*\n")
_LEADING_ECHO_LINE_RE = re.compile(
    r"^[ \t]*<complete\s+[^>]{0,120}\bsource[^>]{0,120}>[ \t]*\r?\n",
    re.IGNORECASE,
)
_TRAILING_FENCE_RE = re.compile(r"\n```[ \t]*\s*$")
_TRAILING_TAG_RE = re.compile(
    r"(?:[ \t]*\r?\n)?[ \t]*"
    r"(?:</arg_value>|</tool_call>|<\|eot_id\|>|<\|end_of_text\|>)"
    r"[ \t]*\r?\n?\s*\Z"
)


def is_placeholder_body(body: str) -> bool:
    if not body or not body.strip():
        return True
    return bool(_PLACEHOLDER_RE.match(body.strip()))


def clean_section_body(body: str) -> str:
    cleaned = _LEADING_FENCE_RE.sub("", body, count=1)
    cleaned = _TRAILING_FENCE_RE.sub("\n", cleaned, count=1)

    while True:
        stripped = _TRAILING_TAG_RE.sub("", cleaned, count=1)
        if stripped == cleaned:
            break
        cleaned = stripped

    if is_placeholder_body(cleaned):
        return ""
    cleaned = _LEADING_ECHO_LINE_RE.sub("", cleaned.lstrip("\n"), count=1)
    if is_placeholder_body(cleaned):
        return ""
    return cleaned.strip("\n") + "\n"
