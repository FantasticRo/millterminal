"""Python and language-neutral structural gates for LocalMill."""

from __future__ import annotations

import ast
import builtins
import difflib
import functools
import importlib
import io
import pkgutil
import py_compile
import re
import sys
import tokenize
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from .config import Contract
from .sandbox import Project, is_test_file
from .taint_guard import scan_nonpython_secret_returns


_CANNED_SUCCESS = re.compile(r"success|\bok\b|todo|not[_ ]?implemented", re.IGNORECASE)
_DEFAULT_CONTRACT = Contract()


class Finding(str):
    """A gate finding that remembers which file it came from.

    WHY THIS EXISTS (run 10)
        Every scan below reads the WHOLE project, and that is correct: pytest does
        too, and a defect two files away is still a defect. What was wrong was the
        ATTRIBUTION. A `swap.py` left behind by run 4 -- which died with its chunk
        still `active`, so the quarantine that fires on `blocked` never ran --
        carried the comment ``# Placeholder for fetching reserves and decimals``.
        Every chunk of run 10 then failed validation on it, and BUILD_PROMPT ends
        with a hardcoded two-file output format, so the builder was structurally
        incapable of fixing the file it was being blamed for. It re-emitted its own
        (correct) module, the stagnation guard read that as defiance, and two chunks
        blocked in 91 seconds without a single defect of their own.

        Knowing the file is what lets the loop tell "this chunk is wrong" from
        "this workspace is dirty". They need opposite responses and had the same one.

    Subclasses `str` so every existing caller -- ``"\\n".join(problems)``, the tests
    that assert on message text -- is unaffected.
    """

    rel: str

    def __new__(cls, rel: str, text: str) -> "Finding":
        obj = super().__new__(cls, text)
        obj.rel = rel
        return obj


@dataclass(frozen=True)
class Debris:
    """Findings in files the current chunk does not own, and cannot write.

    Not a chunk failure. Carried on ``StageResult.payload`` so the engine can sweep
    the offending files and re-validate instead of spending the chunk's attempts on
    a diagnosis it has no way to act on.
    """

    files: tuple[str, ...]
    findings: tuple[str, ...]
    headline: str = ""

    def text(self) -> str:
        return self.headline + "\n".join(self.findings)


def as_debris(result: "StageResult | None") -> Debris | None:
    """The Debris verdict on a validate result, if that is what it is."""
    payload = getattr(result, "payload", None)
    return payload if isinstance(payload, Debris) else None


def _split_findings(
    findings: list, owned: Collection[str] | None,
) -> tuple[list, list]:
    """Partition findings into (this chunk's, somebody else's).

    ``owned=None`` means "no chunk is in context" -- preflight, or a direct call
    from a test -- and every finding counts. That default is what keeps this from
    being a way to forgive anything: a finding is only ever reclassified when there
    is a specific chunk that provably could not have written the file.
    """
    if owned is None:
        return list(findings), []
    owned = {str(o).replace("\\", "/").lstrip("./") for o in owned}
    mine, foreign = [], []
    for f in findings:
        rel = getattr(f, "rel", None)
        (mine if rel is None or rel in owned else foreign).append(f)
    return mine, foreign


def _compile_check(project: Project) -> list[str]:
    problems = []
    for p in project.files("**/*.py"):
        try:
            py_compile.compile(str(p), doraise=True, cfile=str(p) + "c")
        except py_compile.PyCompileError as e:
            problems.append(Finding(
                project.rel(p),
                f"{project.rel(p)}: {e.msg.strip().splitlines()[-1][:200]}",
            ))
        finally:
            Path(str(p) + "c").unlink(missing_ok=True)
    return problems


def _is_stub_body(
    node: ast.FunctionDef | ast.AsyncFunctionDef, *, is_override: bool = False,
) -> str | None:
    """Return a reason if this function is a placeholder, else None.

    Deliberately narrow. It fires on the exact shapes a model emits when it is
    faking completion, and stays quiet on legitimate one-line functions like
    ``return self._total`` or a real ``raise NotImplementedError``.

    On a class with explicit base classes (``is_override=True``, e.g. an
    ``html.parser.HTMLParser`` or visitor subclass), a method whose body is
    ``pass``, ``...`` or ``return None`` is a standard no-op callback override,
    not a faked top-level API implementation.
    """
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]  # drop the docstring
    if not body:
        return "empty body"
    if len(body) != 1:
        return None

    only = body[0]
    if isinstance(only, ast.Pass):
        return None if is_override else "body is only `pass`"
    if isinstance(only, ast.Expr) and isinstance(only.value, ast.Constant) and only.value.value is Ellipsis:
        return None if is_override else "body is only `...`"
    if isinstance(only, ast.Return):
        val = only.value
        if val is None or (isinstance(val, ast.Constant) and val.value is None):
            return None if is_override else "body is only `return None`"
        if isinstance(val, (ast.Dict, ast.List, ast.Set)) and not getattr(val, "keys", None) \
                and not getattr(val, "elts", None):
            return "body returns an empty container placeholder"
        try:
            literal = ast.literal_eval(val)
        except (ValueError, TypeError, SyntaxError):
            return None
        if isinstance(literal, dict) and _CANNED_SUCCESS.search(repr(literal)):
            return f"body returns a canned success literal {literal!r}"
    return None


# 0x + 40 hex: an EVM address. This repo is a DeFi toolkit, so a wrong one is not a
# cosmetic defect -- it is funds sent to a contract that does not exist.
_EVM_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
_SEQ = "0123456789abcdef" * 3
_PLACEHOLDER_WORDS = ("deadbeef", "cafebabe", "baadf00d", "feedface", "8badf00d")


def _fabricated_address(addr: str) -> str | None:
    """Return a reason if `addr` is an obviously synthetic EVM address, else None.

    WHY THIS EXISTS, and why it is separate from the stub scan
        Run 2 sealed a chunk containing::

            supported_pairs = {('WBNB','USDT'): '0x1234567890abcdef1234567890abcdef12345678'}

        while the *same model*, in a *sibling file*, wrote the genuine PancakeSwap
        router, WBNB and USDT addresses. It gets real constants right where it knows
        them and invents them where it does not -- and the generated test asserted
        the invented one, so the suite passed and locked the lie in.

        The stub scan cannot catch this: the function is fully implemented, returns a
        real value, and raises properly on bad input. Nothing about its *shape* is
        wrong. Only the constant is a lie, and a lie that looks exactly like the truth
        is the most dangerous output this loop can produce.

    The rules are deliberately conservative -- they fire on structure no real address
    has, never on entropy alone -- because a false positive here blocks correct work.
    Verified against the three genuine addresses from that run, none of which trip.
    """
    body = addr[2:].lower()

    # The general rule, and the one that matters: a repeating period. Every fake
    # address seen so far is a short block typed twice or more --
    # '1234567890abcdef' x2.5, 'abcdef' x6.7, 'deadbeef' x5, 'a' x40. A genuine
    # address is the tail of a hash and has no period at all.
    #
    # This subsumes the cases hand-written first, which is why they are gone: a
    # dedicated "both halves identical" check is just period 20, and "all one
    # character" is period 1. The first version of this function tested for a
    # *hex-sequential* run and therefore missed the exact address that prompted it,
    # because '1234567890abcdef' counts up in decimal and then jumps to 'abcdef' --
    # after '9' hex order gives 'a', not '0'.
    for period in range(1, 21):
        if all(body[i] == body[i - period] for i in range(period, len(body))):
            return f"repeats every {period} characters ({body[:period]!r})"

    if len(set(body)) <= 5:
        return f"only {len(set(body))} distinct hex digits"

    for n in range(len(body) - 11):
        if body[n : n + 12] in _SEQ:
            return f"contains the sequential run {body[n:n + 12]!r}"

    for word in _PLACEHOLDER_WORDS:
        if body.count(word) >= 2 or body.startswith(word * 2):
            return f"built from the placeholder {word!r}"

    return None


# Bech32-style chain addresses (BNB Beacon, Cosmos, Osmosis). Matched with a LOOSE
# charset on purpose: run 3's test used `bnb1234567890abcdef1234567890abcdef123456`,
# which contains 'b' and is therefore not valid bech32 at all -- a strict charset
# would not have matched it, and so would not have flagged it.
_BECH32_ADDRESS = re.compile(r"\b((?:bnb|tbnb|cosmos|osmo)1[a-z0-9]{20,70})\b")
# bech32 excludes these four to avoid transcription errors, so their presence in the
# data part is proof the string was typed rather than derived.
_BECH32_EXCLUDED = set("bio1")


def _fabricated_bech32(addr: str) -> str | None:
    """Return a reason if `addr` is an obviously synthetic bech32 address."""
    prefix, _, body = addr.partition("1")
    if not body:
        return None
    bad = sorted(_BECH32_EXCLUDED & set(body))
    if bad:
        return f"contains {','.join(bad)!r}, which bech32 never encodes"
    for period in range(1, min(21, len(body))):
        if all(body[i] == body[i - period] for i in range(period, len(body))):
            return f"repeats every {period} characters ({body[:period]!r})"
    if len(set(body)) <= 5:
        return f"only {len(set(body))} distinct characters"
    return None


def _fabrication_advice(rel: str, contract: Contract) -> str:
    """The fix that actually applies to the file the finding is in.

    RUN 12. Chunk 3 had to test an ABI encoder, which needs addresses as INPUT, so
    the model reached for `0x1234567890...`. The fabrication gate refused it --
    correctly; it is invented -- and then told it to "look it up and cite the
    source, or raise NotImplementedError until you can". That is sound advice for a
    production constant and useless for a test fixture: there is nothing to look up,
    and raising would make the test prove nothing. The builder had no legal way to
    write the test and rebuilt the same file twice.

    A refusal that does not name a reachable remedy is a dead end dressed up as a
    diagnosis -- the same lesson as run 5's infeasible verdict. Test files get told
    to use the verified constants, which are already in their prompt and already
    pass this gate.
    """
    if not is_test_file(rel):
        return ""
    verified = [
        addr for fact in contract.reference_facts
        for addr in _EVM_ADDRESS.findall(fact)
    ]
    if not verified:
        return (
            " -- a test needs a REAL address as input; an invented placeholder is "
            "still an invented address. Derive it, or take it from the caller."
        )
    return (
        " -- a test needs a REAL address as input. Do NOT invent a placeholder; "
        "use one of the verified constants from your prompt, e.g. "
        + ", ".join(verified[:3])
    )


def _fabrication_scan(project: Project, contract: Contract | None = None) -> list[str]:
    """Flag invented-looking constants anywhere in the project, tests included.

    Tests are scanned too, and that is the point: the generated test is what makes a
    fabricated constant look verified.

    KNOWN LIMIT, measured on run 3. This is a *structural* check, and structure only
    catches an address a human typed out. Chunk 2's generated test asserted
    ``0x25d398326f99059fF775485246999027B3197955`` -- the genuine BSC USDT address
    with the leading `5` changed to a `2`, asserted as a *pair* address. It has full
    entropy and no period, so the scan is correctly silent and the value is still a
    lie. `require_known_addresses` is the only real answer to that class, which is
    why it exists; it is off by default because it also blocks legitimately derived
    addresses.
    """
    contract = contract or _DEFAULT_CONTRACT
    known = contract.known_addresses
    problems = []
    for p in _project_files(project):
        rel = project.rel(p)
        text = p.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for addr in _EVM_ADDRESS.findall(line):
                if addr.lower() in known:
                    continue  # human-verified; never a finding
                reason = _fabricated_address(addr)
                if reason is None and contract.require_known_addresses:
                    reason = "is not in the contract's human-verified address list"
                if reason:
                    problems.append(Finding(
                        rel,
                        f"{rel}:{lineno} {addr} looks invented ({reason})"
                        + _fabrication_advice(rel, contract),
                    ))
            for addr in _BECH32_ADDRESS.findall(line):
                if addr.lower() in known:
                    continue
                reason = _fabricated_bech32(addr)
                if reason:
                    problems.append(Finding(
                        rel, f"{rel}:{lineno} {addr} looks invented ({reason})"))
    return problems


# ---------------------------------------------------------------------------
# imports, comments, secrets, assertions -- the four gaps run 3 walked through
# ---------------------------------------------------------------------------

def _local_module_names(project: Project) -> set[str]:
    """Top-level names that resolve inside the project itself."""
    names = {"tests"}
    for p in project.files("**/*.py"):
        rel = project.rel(p)
        head = rel.split("/", 1)
        names.add(head[0] if len(head) > 1 else Path(rel).stem)
    return names | _bare_module_names(project) | _touched_folder_names(project)


def _touched_folder_names(project: Project) -> set[str]:
    """Top-level folders named by `allow_globs` that are NOT shadowed by `X/X.py`."""
    shadowed = _shadowed_folders(project)
    out: set[str] = set()
    for glob in getattr(project, "allow_globs", ()) or ():
        head = str(glob).replace("\\", "/").split("/", 1)
        if len(head) > 1 and head[0].isidentifier() and head[0] not in shadowed:
            out.add(head[0])
    return out


def _bare_module_names(project: Project) -> set[str]:
    """Modules in a folder that is NOT a package, importable by their bare stem.

    WHY (project-a/t02, 2026-10-09). `report_tools/`
    has no `__init__.py`, so pytest's prepend import mode puts that folder on
    `sys.path` and a test beside `report_sources.py` imports it as
    `from report_sources import get_source` -- the way every sibling
    test in that folder already does. `_local_module_names` knew nested files only
    by their folder name, so `_import_scan` refused that one working import as
    "not available" while `_missing_import_scan` was suggesting exactly it. The
    builder had no legal import left, and two attempts died on it.

    Read from the globs as well as the disk for the same reason as
    `_first_party_names`: the prompt is built before the module exists.
    """
    rels = [project.rel(p) for p in project.files("**/*.py")]
    for glob in getattr(project, "allow_globs", ()) or ():
        g = str(glob).replace("\\", "/")
        if g.endswith(".py") and not any(c in g for c in "*?["):
            rels.append(g)
    names: set[str] = set()
    for rel in rels:
        parent, _, leaf = rel.rpartition("/")
        if not parent or is_test_file(rel) or leaf == "conftest.py":
            continue
        folder = project.root / parent
        # A folder the card has yet to create may become a package: don't guess.
        if not folder.is_dir() or (folder / "__init__.py").exists():
            continue
        stem = leaf[:-3]
        if stem.isidentifier():
            names.add(stem)
    return names


def _shadowed_folders(project: Project) -> set[str]:
    """Top-level folders `X/` that contain `X.py` and no `__init__.py`.

    Under pytest a test inside `X/` sees `X/` first on `sys.path`, so `import X`
    is the module FILE `X/X.py`, never the folder, and `from X.mod import f`
    fails with `'X' is not a package`. `report_tools/report_tools.py`
    is the live case. Naming such a folder as an importable package in the prompt
    is what steered the builder into the dotted import in the first place.
    """
    out: set[str] = set()
    for glob in getattr(project, "allow_globs", ()) or ():
        head = str(glob).replace("\\", "/").split("/", 1)
        if len(head) > 1 and head[0].isidentifier():
            folder = project.root / head[0]
            if (folder / f"{head[0]}.py").is_file() and not (folder / "__init__.py").exists():
                out.add(head[0])
    return out


def _first_party_names(project: Project) -> list[str]:
    """Project packages to NAME in the prompt as importable.

    Derived from `allow_globs`, NOT from the files on disk, because the prompt
    is built before the build writes anything: on a card that creates
    `telemetry/read_claudelocal.py` from nothing, `_local_module_names` sees no
    `telemetry/` file yet and would name nothing at the one moment the builder
    most needs to be told the package exists. The globs are known up front and
    are the same set the gate allows.

    "tests" is dropped: `_local_module_names` seeds it so a test package never
    trips the scan, which is right for the gate and noise in a prompt.

    A shadowed folder (see `_shadowed_folders`) is dropped too, unless it is also
    the stem of a module the card touches: then the name means that module.
    """
    names = {n for n in _local_module_names(project) if n != "tests"}
    for glob in getattr(project, "allow_globs", ()) or ():
        head = str(glob).replace("\\", "/").split("/", 1)
        if len(head) > 1 and head[0].isidentifier():
            names.add(head[0])
    names -= _shadowed_folders(project) - _bare_module_names(project)
    return sorted(names)


def _import_scan(project: Project, contract: Contract) -> list[str]:
    """Refuse imports the contract does not allow.

    WHY THIS IS THE MOST IMPORTANT GATE HERE
        "Standard library only" existed for the whole of runs 1-3 as a single line
        of prompt text and nothing else. `py_compile` does not resolve imports and
        the stub scan never looked at them, so run 3's `client.py` sailed through
        with `import requests` and a live `requests.post()` to an RPC endpoint.
        It blocked only because `pytest-mock` happens not to be installed -- and
        `validate` *executes* the generated tests, so a sealed chunk would have
        made outbound requests from inside the sandbox.

        This is therefore a jail repair, not a style check.
    """
    allowed = set(sys.stdlib_module_names) | {"pytest"} | set(contract.allow_imports)
    allowed |= _local_module_names(project)
    shadowed = _shadowed_folders(project)
    problems: list[str] = []
    for p in project.files("**/*.py"):
        rel = project.rel(p)
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError:
            continue  # the compile check already reported this
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found = [a.name.split(".")[0] for a in node.names]
                via_folder = [a.name.split(".", 1) for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:  # a relative import stays inside the project
                    continue
                found = [(node.module or "").split(".")[0]]
                via_folder = [(node.module or "").split(".", 1)]
                if node.module in shadowed:  # `from X import mod`, mod a file in X/
                    via_folder += [[node.module, a.name] for a in node.names
                                   if (project.root / node.module / f"{a.name}.py").is_file()]
            else:
                continue
            # pytest would fail these with "'X' is not a package", which the
            # builder read twice on t02 and answered with byte-identical files.
            for parts in via_folder:
                if len(parts) == 2 and parts[0] in shadowed:
                    head, sub = parts
                    problems.append(Finding(
                        rel,
                        f"{rel}:{node.lineno} imports {sub!r} through {head!r}, but "
                        f"{head}/ is not a package and {head}/{head}.py shadows it "
                        f"under pytest -- import the module by its bare name: "
                        f"`from {sub.split('.')[0]} import ...`",
                    ))
            for name in found:
                if name and name not in allowed:
                    problems.append(Finding(
                        rel,
                        f"{rel}:{node.lineno} imports {name!r}, which is not available",
                    ))
    return problems


def _autofix_shadowed_imports(project: Project, body: str) -> tuple[str, list[str]]:
    """Rewrite imports through a shadowed folder to the bare form, before validate.

    `_import_scan` refuses these with the exact fix in hand, and that was not
    enough: project-a/t12 (2026-10-11) read the fix seven times
    per chunk across four attempts and kept writing
    `from report_tools.report_acceptance import ...`, so its test
    file never sealed and verify found nothing. t02 hit the same wall two days
    earlier. A rewrite the gate can state exactly is one the model must not be
    trusted to perform: this does it, model-free, and reports what it changed.

    Covers the three shapes the scan refuses, one statement per line:
        from X.mod import a, b      -> from mod import a, b
        import X.mod as m           -> import mod as m
        from X import mod [as m]    -> import mod [as m]   (every name a file in X/)
    Anything else (`import X.mod` without an alias, whose call sites name
    `X.mod.f`) is left for the scan to refuse, because rewriting the import alone
    would break every use of it.
    """
    shadowed = _shadowed_folders(project)
    if not shadowed:
        return body, []
    try:
        tree = ast.parse(body)
    except SyntaxError:
        return body, []  # the compile check reports it
    lines = body.split("\n")
    fixes: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        idx = node.lineno - 1
        if not 0 <= idx < len(lines):
            continue
        line = lines[idx]
        new = None
        if isinstance(node, ast.ImportFrom) and not node.level and node.module:
            head, _, sub = node.module.partition(".")
            if head not in shadowed:
                continue
            if sub:
                new = re.sub(rf"^(\s*from\s+){re.escape(head)}\.", r"\1", line, count=1)
            elif node.end_lineno == node.lineno and all(
                    (project.root / head / f"{a.name}.py").is_file() for a in node.names):
                indent = line[:len(line) - len(line.lstrip())]
                names = ", ".join(a.name + (f" as {a.asname}" if a.asname else "")
                                  for a in node.names)
                new = f"{indent}import {names}"
        elif isinstance(node, ast.Import) and len(node.names) == 1:
            alias = node.names[0]
            head, _, sub = alias.name.partition(".")
            if head in shadowed and sub and alias.asname and node.end_lineno == node.lineno:
                new = re.sub(rf"^(\s*import\s+){re.escape(head)}\.", r"\1", line, count=1)
        if new is not None and new != line:
            lines[idx] = new
            fixes.append(f"{line.strip()}  ->  {new.strip()}")
    return "\n".join(lines), fixes


@functools.lru_cache(maxsize=None)
def _module_symbols(name: str) -> frozenset[str] | None:
    """Public names an installed module actually exports, or None if unimportable.

    Cached because validate runs per attempt and importing eth_abi is not free.

    A package's submodules count as exports even when `__init__` never imports
    them: `from sample_pkg import fork` is valid Python. Without this, a package
    with an empty `__init__` "exports" nothing and every such import is refused
    with an empty suggestion list (Flint trial Phase B, B2 bucket, 2026-11-15).
    """
    try:
        mod = importlib.import_module(name)
    except Exception:  # noqa: BLE001 - an unimportable module is the import gate's job
        return None
    names = {n for n in dir(mod) if not n.startswith("_")}
    for info in pkgutil.iter_modules(getattr(mod, "__path__", None) or []):
        if not info.name.startswith("_"):
            names.add(info.name)
    return frozenset(names)


def _submodule_hint(root: str, name: str) -> str:
    """Point `from root import name` at the one-level submodule that exports `name`."""
    try:
        mod = importlib.import_module(root)
    except Exception:  # noqa: BLE001
        return ""
    paths = getattr(mod, "__path__", None)
    if not paths:
        return ""
    lowered = name.lower()
    for info in pkgutil.iter_modules(paths):
        if info.name.startswith("_"):
            continue
        syms = _module_symbols(f"{root}.{info.name}")
        if not syms:
            continue
        exact = name if name in syms else next((s for s in sorted(syms) if s.lower() == lowered), None)
        if exact:
            return f"use `from {root}.{info.name} import {exact}`"
    return ""


def _preexisting_import_from_pairs(orig_text: str | None) -> set[tuple[str, str]]:
    if not orig_text:
        return set()
    try:
        otree = ast.parse(orig_text)
    except SyntaxError:
        return set()
    pairs: set[tuple[str, str]] = set()
    for node in ast.walk(otree):
        if isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for a in node.names:
                pairs.add((node.module, a.name))
    return pairs


def _symbol_scan(project: Project, contract: Contract) -> list:
    """Refuse `from X import name` when the installed X has no `name`.

    WHY (run 11, chunk 3). The model wrote::

        from eth_abi import encode_abi

    which is the eth-abi 2.x/3.x spelling. Installed here is 5.2.0, where it is
    `encode`. pytest reported `ImportError: cannot import name 'encode_abi'` at
    COLLECTION time, which aborts the whole session, and `ImportError` is on the
    self-explanatory list so review was skipped. The builder therefore got the raw
    error and no correction -- and it cannot correct this from the error text,
    because the text says what is absent and never what is present. It re-emitted
    the same import and was blocked for not responding to feedback.

    This is the same hole `reference_facts` was made for, one level down: the
    contract said `eth_abi` was allowed and nothing said what `eth_abi` CONTAINS,
    so a model whose training data predates the rename had no way to be right.
    Naming the real exports turns an unfixable error into a one-line fix, and it
    is exact work, so it belongs in Python rather than in a model's guess.

    Scoped to the contract's own `allow_imports`: those are the packages a human
    put in the contract, version drift is where this class of error lives, and it
    keeps validate from importing the world.
    """
    allowed = {m for m in contract.allow_imports if m}
    if not allowed:
        return []
    originals = getattr(project, "_originals", None) or {}
    problems: list = []
    for p in project.files("**/*.py"):
        rel = project.rel(p)
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError:
            continue
        baseline_imports = _preexisting_import_from_pairs(originals.get(rel))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level:
                continue
            root = (node.module or "").split(".")[0]
            if root not in allowed:
                continue
            have = _module_symbols(node.module)
            if have is None:
                continue  # not installed: the import gate reports that, not this
            for alias in node.names:
                if alias.name == "*" or alias.name in have:
                    continue
                if (node.module, alias.name) in baseline_imports:
                    continue
                if (project.root / root).is_dir():
                    mod_parts = (node.module or "").split(".")
                    if (project.root.joinpath(*mod_parts, f"{alias.name}.py").is_file()
                            or project.root.joinpath(*mod_parts, alias.name).is_dir()):
                        continue
                near = difflib.get_close_matches(alias.name, sorted(have), n=3, cutoff=0.5)
                suggestion = (
                    f"did you mean {', '.join(repr(n) for n in near)}?" if near
                    else f"it exports: {', '.join(sorted(have)[:12])}"
                )
                if node.module == root:
                    hint = _submodule_hint(root, alias.name)
                    if hint:
                        suggestion = f"{hint}; {suggestion}"
                problems.append(Finding(
                    rel,
                    f"{rel}:{node.lineno} imports {alias.name!r} from "
                    f"{node.module!r}, which has no such name -- {suggestion}",
                ))
    return problems


def _defined_names(tree: ast.AST) -> set[str]:
    """Top-level names a module binds: defs, classes, assignments and imports."""
    out: set[str] = set()
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            out.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.Assign):
            out.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
    return out


def _missing_import_scan(project: Project) -> list:
    """Refuse a call to a sibling chunk's function that was never imported.

    WHY (run 11, chunk 4). BUILD_PROMPT shows the already-built modules under
    "ALREADY BUILT (import from these rather than redefining them)", and the model
    duly *called* chunk 2's function::

        router_address = get_pancake_swap_contract()

    without ever importing it. `NameError` at test time, review skipped as
    self-explanatory, identical rebuild, blocked. Being shown a function and being
    told to import it are not the same instruction, and a 7B coder conflates them.

    DELIBERATELY NARROW. This fires only when the name is defined in ANOTHER file
    of this project -- which is what makes the message exact ("add
    `from contract import get_pancake_swap_contract`") and what keeps it from
    becoming a half-written linter. An undefined name that is undefined everywhere
    is left to pytest, where the traceback is already clear.
    """
    trees: dict[str, ast.AST] = {}
    for p in project.files("**/*.py"):
        rel = project.rel(p)
        try:
            trees[rel] = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError:
            continue

    # name -> the module that defines it
    provider: dict[str, str] = {}
    for rel, tree in trees.items():
        if is_test_file(rel):
            continue
        for node in getattr(tree, "body", []):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                provider.setdefault(node.name, rel)

    problems: list = []
    for rel, tree in trees.items():
        # Every way a name can come to exist in this file, collected into one flat
        # set. Deliberately over-permissive -- scope is ignored, so a parameter in
        # one function suppresses the finding everywhere in the module. That trade
        # is the right way round: a false negative here costs one pytest cycle with
        # a clear traceback, a false positive blocks correct work on every attempt.
        local = _defined_names(tree) | set(dir(builtins))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                a = node.args
                local.update(x.arg for x in a.posonlyargs + a.args + a.kwonlyargs)
                if a.vararg:
                    local.add(a.vararg.arg)
                if a.kwarg:
                    local.add(a.kwarg.arg)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    local.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                # Not just module level: `def f(): from contract import g` binds g.
                local.update(x.asname or x.name.split(".")[0] for x in node.names)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                local.add(node.name)  # `except E as e` binds a bare str, not a Name
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                local.update(node.names)
            elif isinstance(node, ast.ClassDef):
                local.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                local.add(node.id)

        seen: set[str] = set()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            name = node.func.id
            if name in local or name in seen:
                continue
            owner = provider.get(name)
            if owner is None or owner == rel:
                continue
            seen.add(name)
            module = Path(owner).stem
            problems.append(Finding(
                rel,
                f"{rel}:{node.lineno} calls {name}(), which is defined in {owner} "
                f"but never imported here -- add `from {module} import {name}`",
            ))
    return problems


# The words a model uses when it knows it is faking. Matched in COMMENTS only --
# see _placeholder_comment_scan for why that distinction is the whole point.
_PLACEHOLDER_COMMENT = re.compile(
    r"\b(placeholder|simplified|simplification|for now|dummy|stub(?:bed)?|fake[ds]?|"
    r"in practice|in a real|in reality|real implementation|actual implementation|"
    r"todo|fixme|not implemented yet|pretend|mock(?:ed)? (?:value|data)|example only)\b",
    re.IGNORECASE,
)


def _project_files(project: Project) -> list[Path]:
    """Files belonging to the active language profile, preserving snapshot order."""
    return sorted({p for pattern in project.profile.snapshot_patterns for p in project.files(pattern)})


def _placeholder_comment_scan(project: Project) -> list[str]:
    """Flag a module that describes itself as provisional.

    WHY IT IS SEPARATE FROM THE STUB SCAN
        `ast.parse` discards comments by construction, so the single most reliable
        confession a model makes is invisible to every AST-based check. Run 3's two
        most dangerous modules both said so out loud::

            # Placeholder for actual signing logic
            signed_hex = "0x" + private_key[:16] * 2  # Simplified example

            # Placeholder logic to resolve token contract addresses by symbol
            # PancakeSwap pair creation formula (simplified example)

        Neither is a stub by *shape* -- both compute and return a real value -- so
        `_is_stub_body` was correctly silent. Reading the comments would have
        blocked both on attempt 1, roughly ten minutes earlier, on the models' own
        evidence. This subsumes the narrower "computed return next to a placeholder
        comment" rule: the file is refused either way, and by file:line.

    Tokenised rather than regexed over raw text, so a string literal like
    ``"TODO list app"`` or a docstring discussing placeholders is not a finding.
    Tests are exempt: "# dummy value" in a fixture is ordinary test-writing.
    """
    problems = []
    for p in _project_files(project):
        rel = project.rel(p)
        if project.profile.is_test_file(rel):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        comments = []
        if project.profile.name == "python":
            try:
                toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
            except (tokenize.TokenError, IndentationError, SyntaxError):
                continue  # compile check owns this
            comments = [(tok.start[0], tok.string) for tok in toks if tok.type == tokenize.COMMENT]
        else:
            for lineno, line in enumerate(text.splitlines(), start=1):
                for match in re.finditer(r"(?://|<!--)(.*?)(?:-->)?$|/\*(.*?)\*/", line):
                    comments.append((lineno, match.group(1) or match.group(2) or ""))
        for lineno, comment in comments:
            m = _PLACEHOLDER_COMMENT.search(comment)
            if m:
                problems.append(Finding(
                    rel,
                    f"{rel}:{lineno} calls itself {m.group(1).lower()!r}: "
                    f"{comment.strip()[:90]}",
                ))
    return problems


# Parameter names whose value must never be handed back to the caller.
_SECRET_HINTS = ("private_key", "privatekey", "secret", "mnemonic", "seed_phrase",
                 "passphrase", "password", "api_key", "apikey", "priv_key")


def _is_secret_name(name: str) -> bool:
    low = name.lower()
    return any(h in low for h in _SECRET_HINTS)


def _secret_leak_scan(project: Project) -> list[str]:
    """Refuse a function that returns something built out of a secret it was given.

    WHY: run 3's `sign.py` produced the most dangerous single line either run has
    written::

        signed_hex = "0x" + private_key[:16] * 2  # Simplified example

    That returns the first 16 hex characters of the caller's private key, doubled,
    labelled as a signature. It is fully implemented, returns a plausible string,
    and raises correctly on bad input, so neither the stub scan nor the fabrication
    scan had anything to say. Only a length assertion in the generated test blocked
    it; a laxer assertion would have sealed it and whatever consumed the return
    value would have logged half a private key.

    PASSING a secret to a call is fine and normal (`return ecdsa_sign(key, tx)`).
    Slicing it, formatting it, concatenating it or returning it bare is not, so the
    rule is: the secret may appear in a return expression only as an argument to a
    call.
    """
    problems = []
    if project.profile.name != "python":
        for p in _project_files(project):
            rel = project.rel(p)
            if project.profile.is_test_file(rel):
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            for lineno in scan_nonpython_secret_returns(text):
                problems.append(Finding(
                    rel, f"{rel}:{lineno} returns a value built from a secret parameter",
                ))
        return problems
    for p in project.files("**/*.py"):
        rel = project.rel(p)
        if is_test_file(rel):
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError:
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            args = fn.args
            tainted = {
                a.arg for a in (args.posonlyargs + args.args + args.kwonlyargs)
                if _is_secret_name(a.arg)
            }
            if not tainted:
                continue
            origin = {name: name for name in tainted}  # var -> the secret it came from

            # Propagate through local assignments to a fixed point. Run 3's sign.py
            # never returns the parameter directly -- it builds `signed_hex` from it
            # and returns that, so a scan that only reads the return expression sees
            # nothing. One level of indirection is all it takes, and models write it
            # by default.
            changed = True
            while changed:
                changed = False
                for node in ast.walk(fn):
                    if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                        continue
                    src = _exposed_taint(node.value, tainted) if node.value else None
                    if not src:
                        continue
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for t in targets:
                        for name in ast.walk(t):
                            if isinstance(name, ast.Name) and name.id not in tainted:
                                tainted.add(name.id)
                                origin[name.id] = origin.get(src, src)
                                changed = True

            for ret in ast.walk(fn):
                if not isinstance(ret, ast.Return) or ret.value is None:
                    continue
                src = _exposed_taint(ret.value, tainted)
                if src:
                    root = origin.get(src) or src
                    via = "" if src == root else f" (via {src!r})"
                    problems.append(Finding(
                        rel,
                        f"{rel}:{ret.lineno} {fn.name}() returns a value built from "
                        f"the secret parameter {root!r}{via}",
                    ))
                    break
    return problems


def _exposed_taint(expr: ast.AST, tainted: set[str]) -> str | None:
    """Name of a tainted variable this expression exposes directly, if any.

    Passing a secret INTO a call is normal and correct (``return sign(key, tx)``,
    ``hashlib.sha256(key).digest()``). Slicing it, formatting it, concatenating it
    or handing it back bare is not. So a name reached through a Call is shielded
    and everything else counts.
    """
    shielded = {
        id(sub)
        for node in ast.walk(expr) if isinstance(node, ast.Call)
        for sub in ast.walk(node) if isinstance(sub, ast.Name)
    }
    for node in ast.walk(expr):
        if isinstance(node, ast.Name) and node.id in tainted and id(node) not in shielded:
            return node.id
    return None


def _assertion_scan(project: Project, contract: Contract) -> list[str]:
    """Every test file must actually assert something, `min_assertions` times.

    The build prompt has demanded "at least two real assertions" since day one and
    nothing checked it; `collected > 0` only proves a test *ran*. A generated test
    that calls the function and asserts nothing passes trivially, which is the
    cheapest possible way to fake a green chunk.
    """
    if contract.min_assertions <= 0:
        return []
    problems = []
    for p in project.files("tests/**/*.py"):
        rel = project.rel(p)
        if not Path(rel).name.startswith("test_"):
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError:
            continue
        n = sum(1 for node in ast.walk(tree) if isinstance(node, ast.Assert))
        # `with pytest.raises(...)` is a real check, not an assert statement.
        for node in ast.walk(tree):
            if isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    fn = item.context_expr
                    if isinstance(fn, ast.Call):
                        tail = fn.func.attr if isinstance(fn.func, ast.Attribute) else \
                            getattr(fn.func, "id", "")
                        if tail in ("raises", "warns"):
                            n += 1
        if n < contract.min_assertions:
            problems.append(Finding(
                rel,
                f"{rel}: {n} assertion(s), the contract requires "
                f"{contract.min_assertions}",
            ))
    return problems


def _preexisting_stub_keys(orig_text: str | None) -> set[tuple[str, str]]:
    if not orig_text:
        return set()
    try:
        otree = ast.parse(orig_text)
    except SyntaxError:
        return set()
    keys: set[tuple[str, str]] = set()
    for node in otree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            reason = _is_stub_body(node, is_override=False)
            if reason:
                keys.add((node.name, reason))
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    reason = _is_stub_body(item, is_override=False)
                    if reason:
                        keys.add((f"{node.name}.{item.name}", reason))
    return keys


def _stub_scan(project: Project) -> list[str]:
    problems = []
    originals = getattr(project, "_originals", None) or {}
    for p in project.files("**/*.py"):
        rel = project.rel(p)
        if is_test_file(rel):
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError:
            continue  # the compile check already reported this
        baseline_stubs = _preexisting_stub_keys(originals.get(rel))
        override_methods: set[int] = set()
        method_qualname: dict[int, str] = {}
        for cls in ast.walk(tree):
            if isinstance(cls, ast.ClassDef):
                for item in cls.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        method_qualname[id(item)] = f"{cls.name}.{item.name}"
                if cls.bases:
                    non_object = [
                        b for b in cls.bases
                        if not (isinstance(b, ast.Name) and b.id == "object")
                    ]
                    if non_object:
                        for item in cls.body:
                            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                                override_methods.add(id(item))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("_") and node.name != "__init__":
                    continue
                reason = _is_stub_body(node, is_override=id(node) in override_methods)
                if reason:
                    qname = method_qualname.get(id(node), node.name)
                    if (qname, reason) in baseline_stubs:
                        continue
                    problems.append(Finding(
                        rel, f"{rel}:{node.lineno} {node.name}(): {reason}"))
    return problems


def _language_agnostic_checks(project: Project, contract: Contract) -> "list[tuple[str, callable]]":
    """Structural checks that apply to every language profile."""
    return [
        ("the code says of itself that it is provisional. A comment admitting a "
         "placeholder is a placeholder, whatever the body computes -- implement it "
         "or raise NotImplementedError:\n",
         lambda: _placeholder_comment_scan(project)),
        ("a secret is being returned to the caller. A value derived from a private "
         "key is not a signature, and it leaks the key to whatever consumes it. Use "
         "a real primitive or raise NotImplementedError:\n",
         lambda: _secret_leak_scan(project)),
        ("invented constants found. A wrong address is worse than a missing one: "
         "it passes tests and reaches production. Look it up and cite the source, "
         "or raise NotImplementedError until you can:\n",
         lambda: _fabrication_scan(project, contract)),
    ]


def _python_structural_checks(project: Project, contract: Contract) -> "list[tuple[str, callable]]":
    """Python AST/import checks, kept apart from profile-neutral checks."""

    allowed = ", ".join(sorted(contract.allow_imports)) or "nothing beyond the stdlib"
    return [
        ("does not compile:\n",
         lambda: _compile_check(project)),
        ("forbidden imports. There is no install step: the only packages available "
         f"are the standard library, pytest, and {allowed}. Rewrite using the "
         "standard library, or raise NotImplementedError if that is impossible:\n",
         lambda: _import_scan(project, contract)),
        # Before pytest, because an unresolvable import fails at COLLECTION, which
        # aborts the whole session and tells the builder only what is absent.
        ("imported names that do not exist. The installed package is not the "
         "version you remember; use the names it actually exports:\n",
         lambda: _symbol_scan(project, contract)),
        ("used without importing. Being shown a module under ALREADY BUILT is not "
         "the same as importing it -- add the import:\n",
         lambda: _missing_import_scan(project)),
        ("placeholder implementations found (unimplemented work must raise, "
         "not return a plausible value):\n",
         lambda: _stub_scan(project)),
        *_language_agnostic_checks(project, contract),
        ("the tests do not assert enough to prove anything. A test that runs the "
         "function without checking its result is the cheapest way to fake a green "
         "chunk:\n",
         lambda: _assertion_scan(project, contract)),
    ]


def _structural_checks(project: Project, contract: Contract) -> list[tuple[str, callable]]:
    """Combine shared checks with the active profile's structural checks."""
    if project.profile.name == "python":
        checks = _python_structural_checks(project, contract)
    else:
        checks = list(_language_agnostic_checks(project, contract))
    for check in project.profile.structural_checks:
        checks.append((f"{project.profile.name} structural check failed:\n", lambda check=check: check(project, contract)))
    return checks


