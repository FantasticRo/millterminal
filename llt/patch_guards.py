"""Runaway detection and duplicate top-level definition guard for patch streams."""

import ast
import re


def detect_patch_stream_runaway(text: str, max_blocks: int = 20, max_consecutive_noops: int = 3) -> str:
    if not text:
        return ""
    if type(max_blocks) is not int or max_blocks <= 0:
        return ""
    if type(max_consecutive_noops) is not int or max_consecutive_noops <= 0:
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    header_re = re.compile(r"^[ \t]*<{5,9}[ \t]*SEARCH[^\r\n]*$", re.MULTILINE)
    headers = header_re.findall(normalized)
    if len(headers) > max_blocks:
        return f"patch runaway: >{max_blocks} SEARCH/REPLACE blocks"

    block_re = re.compile(
        r"^[ \t]*<{5,9}[ \t]*SEARCH[^\r\n]*\n(.*?)\n[ \t]*={5,9}[ \t]*(?:REPLACE)?[^\r\n]*\n(.*?)\n[ \t]*>{5,9}[ \t]*REPLACE[^\r\n]*$",
        re.MULTILINE | re.DOTALL,
    )
    seen = set()
    consec_noops = 0
    for match in block_re.finditer(normalized):
        search = match.group(1).strip()
        replace = match.group(2).strip()
        pair = (search, replace)
        if pair in seen:
            return "patch runaway: repeated SEARCH/REPLACE block"
        seen.add(pair)
        if search == replace:
            consec_noops += 1
            if consec_noops >= max_consecutive_noops:
                return f"patch runaway: {max_consecutive_noops} consecutive no-op blocks"
        else:
            consec_noops = 0
    return ""


def find_duplicate_python_toplevel_defs(source: str) -> list:
    if not source:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    counts = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            counts[node.name] = counts.get(node.name, 0) + 1
    return sorted(name for name, count in counts.items() if count > 1)
