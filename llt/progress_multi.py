import re

_EMPTY_SCORE = {"passed": 0, "failed": 0, "errors": 0, "failing": []}

_SUMMARY_RE = re.compile(
    r"(?:Passed|Failed)!\s*-\s*Failed:\s*(\d+)\s*,\s*Passed:\s*(\d+)\s*,\s*Skipped:\s*(\d+)\s*,\s*Total:\s*(\d+)",
    re.IGNORECASE,
)

_FAIL_LINE_RE = re.compile(
    r"^[ \t]*(?:Failed[ \t]+|\[xUnit\.net[ \t]+[^\]]+\][ \t]+)(?P<name>[A-Za-z_][\w.]*(?:\([^)\r\n]*\))?)[ \t]+(?:\[FAIL\]|\[[^\]\r\n]+\])[ \t]*$",
    re.MULTILINE,
)

_TAP_SUMMARY_RE = re.compile(r"^[ \t]*#[ \t]+(pass|fail)[ \t]+(\d+)[ \t]*$", re.MULTILINE)

_NOT_OK_RE = re.compile(r"^not ok[ \t]+\d+[ \t]+-[ \t]+(.+?)(?:[ \t]+#[ \t]+.*)?[ \t]*$", re.MULTILINE)


def _empty_score():
    return {"passed": 0, "failed": 0, "errors": 0, "failing": []}


def parse_dotnet_score_dict(detail: str) -> dict:
    text = detail or ""
    passed = 0
    failed = 0
    for match in _SUMMARY_RE.finditer(text):
        failed = int(match.group(1))
        passed = int(match.group(2))

    failing = set()
    for match in _FAIL_LINE_RE.finditer(text):
        failing.add(match.group("name"))

    return {
        "passed": passed,
        "failed": failed,
        "errors": 0,
        "failing": sorted(failing),
    }


def parse_node_score_dict(detail: str) -> dict:
    text = detail or ""
    passed = 0
    failed = 0
    tap_counts = {}
    for match in _TAP_SUMMARY_RE.finditer(text):
        key = match.group(1)
        value = int(match.group(2))
        tap_counts[key] = value
    passed = tap_counts.get("pass", 0)
    failed = tap_counts.get("fail", 0)

    failing = set()
    for match in _NOT_OK_RE.finditer(text):
        failing.add(match.group(1))

    return {
        "passed": passed,
        "failed": failed,
        "errors": 0,
        "failing": sorted(failing),
    }
