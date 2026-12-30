"""Legacy (non-SDK) .csproj audit helpers."""

import re
import xml.etree.ElementTree as ET

_BOM = "\ufeff"
_LEGACY_NS = "http://schemas.microsoft.com/developer/msbuild/2003"

_LEGACY_RE = re.compile(r"<\s*Project\b", re.IGNORECASE)
_SDK_RE = re.compile(r"<\s*Project\b[^>]*\bsdk\s*=", re.IGNORECASE)

_COMPILE_ITEM_RE = re.compile(
    r"<\s*Compile\b[^>]*?\bInclude\s*=\s*\"([^\"]*)\"",
    re.IGNORECASE,
)


def _strip_bom(value):
    if value.startswith(_BOM):
        return value[1:]
    return value


def is_legacy_csproj(csproj_xml: str) -> bool:
    if not csproj_xml:
        return False
    text = _strip_bom(csproj_xml)
    if _SDK_RE.search(text):
        return False
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return False
    tag = root.tag
    if isinstance(tag, str) and tag.startswith("{"):
        tag = tag.split("}", 1)[1]
    return tag == "Project"


def _normalize_rel(path: str) -> str:
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def extract_compiled_cs_paths(csproj_xml: str) -> list:
    if not is_legacy_csproj(csproj_xml):
        return []
    text = _strip_bom(csproj_xml)
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    found = []
    for item in root.iter():
        tag = item.tag
        if isinstance(tag, str) and tag.startswith("{"):
            tag = tag.split("}", 1)[1]
        if tag != "Compile":
            continue
        include = item.get("Include")
        if not include:
            continue
        norm = _normalize_rel(include)
        if not norm.lower().endswith(".cs"):
            continue
        found.append(norm)
    return sorted(set(found))


_EXCLUDED_DIRS = {"bin", "obj", "tests"}


def _is_excluded(rel: str) -> bool:
    parts = rel.split("/")
    if len(parts) < 2:
        return False
    dirs = [p for p in parts[:-1]]
    lowered = [d.lower() for d in dirs]
    return any(d in _EXCLUDED_DIRS for d in lowered)


def find_orphan_cs_files(csproj_xml: str, disk_cs_rels: list) -> list:
    if not is_legacy_csproj(csproj_xml) or not disk_cs_rels:
        return []
    compiled = set(p.lower() for p in extract_compiled_cs_paths(csproj_xml))
    orphans = []
    for entry in disk_cs_rels:
        if not entry:
            continue
        norm = _normalize_rel(entry.strip())
        if not norm:
            continue
        if not norm.lower().endswith(".cs"):
            continue
        if _is_excluded(norm):
            continue
        if norm.lower() not in compiled:
            orphans.append(norm)
    return sorted(set(orphans))


_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)

_ATTR_RE = re.compile(r"\[(?:TestMethod|Fact|Theory)\b[^\]]*\]")


def _strip_comments(source: str) -> str:
    return _COMMENT_RE.sub(" ", source)


def _block_body(source: str) -> list:
    parts = _ATTR_RE.split(source)
    return parts[1:]


def _has_assertion(source: str) -> bool:
    return re.search(r"\b(?:Assert|CollectionAssert|StringAssert)\.\w+\s*\(", source) is not None


def _is_grep_only_block(source: str) -> bool:
    if not _has_assertion(source):
        return False
    if not re.search(r"\bFile\.(?:ReadAllText|ReadAllLines)\b", source) and not re.search(
        r"\bStringAssert\.(?:Contains|StartsWith|EndsWith|Matches)\b", source
    ):
        return False
    behavioral_source = re.sub(
        r"\b(?:File|Path|Directory|Assert|StringAssert|CollectionAssert|Regex|String|Environment|AppDomain)\.\w+\s*\(",
        " ",
        source,
    )
    if re.search(r"\bnew\s+[A-Z]\w*\s*\(", behavioral_source):
        return False
    if re.search(r"\b[A-Z]\w*\.\w+\s*\(", behavioral_source):
        return False
    return True


def _is_behavioral_block(source: str) -> bool:
    if not _has_assertion(source):
        return False
    behavioral_source = re.sub(
        r"\b(?:File|Path|Directory|Assert|StringAssert|CollectionAssert|Regex|String|Environment|AppDomain)\.\w+\s*\(",
        " ",
        source,
    )
    if re.search(r"\bnew\s+[A-Z]\w*\s*\(", behavioral_source):
        return True
    if re.search(r"\b[A-Z]\w*\.\w+\s*\(", behavioral_source):
        return True
    return False


def is_grep_only_csharp_test(source: str) -> bool:
    if not source:
        return False
    stripped = _strip_comments(source)
    blocks = _block_body(stripped)
    if not blocks:
        return False
    saw_grep_only = False
    saw_behavioral = False
    for block in blocks:
        if _is_grep_only_block(block):
            saw_grep_only = True
        elif _is_behavioral_block(block):
            saw_behavioral = True
        else:
            continue
    if saw_behavioral:
        return False
    return saw_grep_only
