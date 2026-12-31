#!/usr/bin/env python3
"""The write jail.

A 7B model is deciding what files to create, from a prompt it partly wrote itself.
That output is untrusted input, and the only thing standing between it and the rest
of the repo is this module. So the rule is enforced structurally, in one place, and
every write in the app goes through :meth:`Project.write`:

    a resolved path must live under ``workspace/<project>/``. Anything else raises.

Resolution happens before the check (``Path.resolve()``), so ``../../db.py``,
absolute paths, and symlinks pointing outward are all caught by the same test
rather than by three separate string comparisons that each have to be right.
"""

from __future__ import annotations

import fnmatch
import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .config import WORKSPACE
from .lang import PYTHON_PROFILE, LangProfile

_SAFE_NAME = re.compile(r"[^a-zA-Z0-9._-]+")

# Where a blocked chunk's files go so they stop breaking pytest collection for
# every chunk that follows. Excluded from files(), snapshot() and the test run.
QUARANTINE = "_blocked"

# Files a model may not create even inside the sandbox: they change how code runs
# rather than being code under test, and one of them appearing is a sign the model
# has wandered off the task.
FORBIDDEN_NAMES = {
    "conftest.py.bak", "sitecustomize.py", "usercustomize.py",
    ".pth", ".env", "pytest.ini.bak",
}
FORBIDDEN_SUFFIXES = {".pth", ".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".key", ".pem"}


class SandboxViolation(PermissionError):
    """A write was attempted outside the project sandbox, or at a forbidden name."""


def slug(text: str, maxlen: int = 40) -> str:
    """A filesystem-safe project name derived from a goal sentence."""
    s = _SAFE_NAME.sub("-", (text or "").strip().lower()).strip("-.")
    s = re.sub(r"-{2,}", "-", s)
    return (s[:maxlen].rstrip("-.") or "project")


@dataclass
class WriteRecord:
    path: Path
    rel: str
    bytes_written: int
    created: bool


def _norm_rel(rel: str) -> str:
    path = str(rel).replace("\\", "/").lstrip("/")
    while path.startswith("./"):
        path = path[2:]
    return path


def in_globs(rel: str, globs: Sequence[str]) -> bool:
    """Same matching rule as `kanban.gitsafe.in_scope`, kept local so this
    module does not import the board."""
    if not globs:
        return True
    path = _norm_rel(rel)
    for raw in globs:
        g = _norm_rel(raw)
        if not g:
            continue
        if fnmatch.fnmatch(path, g) or fnmatch.fnmatch(Path(path).name, g):
            return True
        if g.endswith("/") and path.startswith(g):
            return True
        if not any(ch in g for ch in "*?[") and path.startswith(g.rstrip("/") + "/"):
            return True
    return False


def is_test_file(rel: str) -> bool:
    """Is `rel` a test file, in EITHER layout this harness sees?

    Native LLT puts tests in `tests/`. A real repository puts them next to the
    code -- `kanban/test_observations_db.py`. Five gates in `stages.py` skipped
    test files with a bare `rel.startswith("tests/")`, so in-repo they silently
    stopped skipping. Defined here rather than there because `chunk_files` needs
    it too and `sandbox` cannot import `stages`.
    """
    rel = str(rel).replace("\\", "/").lstrip("./")
    return rel.startswith("tests/") or Path(rel).name.startswith("test_")


class Project:
    """One sandboxed project directory under ``workspace/``.

    `direct=True` uses `root` itself as the project directory -- the Kanban
    adapter points this at a private git worktree so generated files land in
    the card's tree rather than `LocalMill/workspace/`. Combined with
    `allow_globs` (the card's `touch:`) and `quarantine_enabled=False`, the
    loop will not invent a `_blocked/` folder inside a real repository.
    """

    def __init__(self, name: str, root: Path | None = None, *,
                 direct: bool = False,
                 allow_globs: Sequence[str] = (),
                 quarantine_enabled: bool = True,
                 write_transform: Callable[[str, str, str | None], str] | None = None,
                 splice_targets: dict[str, dict] | None = None,
                 verify_tests: Sequence[str] = (),
                 references: Sequence[tuple[str, str]] = (),
                 profile: LangProfile | None = None,
                 atomic_chunk_files: Sequence[str] = (),
                 auto_patch_min_bytes: int = 0):
        self.name = slug(name)
        # Existing modules at least this large are edited via patch blocks
        # instead of whole-file rewrites. 0 keeps legacy whole-file behavior.
        self.auto_patch_min_bytes = max(0, int(auto_patch_min_bytes))
        self.profile = profile or PYTHON_PROFILE
        self.allow_globs = tuple(allow_globs)
        # Paired non-test files emitted together in a single atomic E1 chunk
        # (e.g. panel.html + panel.css when one cross-file spec test validates both).
        self.atomic_chunk_files = tuple(_norm_rel(p) for p in atomic_chunk_files)
        # Test files the card's verify names but its touch does not: a spec test
        # written by the previous card. Pytest must collect them (else "collected
        # no tests" blocks every impl card of a spec/impl pair) yet they stay
        # outside allow_globs, so the loop still cannot edit them.
        self.verify_tests = tuple(_norm_rel(t) for t in verify_tests)
        # Read-only material the card points at ("read pure-contracts.md
        # section lifecycle") as (label, text) pairs the caller has already
        # cut down to the named section. Shown in every snapshot, never
        # writable. See `snapshot`.
        self.references = tuple((str(l), str(t)) for l, t in references)
        self.quarantine_enabled = bool(quarantine_enabled)
        self.write_transform = write_transform
        self.splice_targets = dict(splice_targets) if splice_targets else {}
        self._originals: dict[str, str | None] = {}
        # Bytes each file held when the most recent chunk that owns it SEALED.
        # See `mark_sealed` / `restore_sealed`.
        self._sealed: dict[str, str | None] = {}
        if direct:
            if root is None:
                raise SandboxViolation("direct project requires an explicit root")
            self.root = Path(root).resolve()
            self.root.mkdir(parents=True, exist_ok=True)
        else:
            base = Path(root or WORKSPACE).resolve()
            self.root = (base / self.name).resolve()
            if base not in self.root.parents and self.root != base:
                raise SandboxViolation(
                    f"project root {self.root} escapes workspace {base}")
            self.root.mkdir(parents=True, exist_ok=True)
            (self.root / "tests").mkdir(exist_ok=True)
        # Files that existed (and were big enough) BEFORE any write, so a file
        # the loop itself created in attempt 1 never flips to patch mode on
        # attempt 2+. With empty allow_globs the snapshot is taken lazily, see
        # `_initial_size` / `is_auto_patch_target`.
        self._initial_size: dict[str, int | None] = {}
        self.preexisting_files: frozenset[str] = self._snapshot_preexisting()

    def _snapshot_preexisting(self) -> frozenset[str]:
        if self.auto_patch_min_bytes <= 0 or not self.allow_globs:
            return frozenset()
        found: set[str] = set()
        for raw in self.allow_globs:
            g = _norm_rel(raw)
            if not g or g.endswith("/"):
                continue
            if any(ch in g for ch in "*?["):
                try:
                    cands = [p for p in self.root.glob(g) if p.is_file()]
                except (OSError, ValueError, NotImplementedError):
                    continue
            else:
                cands = [self.root / g]
            for p in cands:
                try:
                    if p.is_file() and p.stat().st_size >= self.auto_patch_min_bytes:
                        found.add(p.relative_to(self.root).as_posix())
                except (OSError, ValueError):
                    continue
        return frozenset(found)

    def _size_before_first_write(self, rel: str) -> int | None:
        if rel not in self._initial_size:
            try:
                p = self.root / rel
                self._initial_size[rel] = p.stat().st_size if p.is_file() else None
            except OSError:
                self._initial_size[rel] = None
        return self._initial_size[rel]

    def is_auto_patch_target(self, rel: str) -> bool:
        """True only for a file that already existed, large enough, before
        this Project wrote anything to it."""
        if self.auto_patch_min_bytes <= 0:
            return False
        rel = _norm_rel(rel)
        if self.allow_globs:
            return rel in self.preexisting_files
        size = self._size_before_first_write(rel)
        return size is not None and size >= self.auto_patch_min_bytes

    # -- the check ---------------------------------------------------------

    def resolve(self, rel: str | Path) -> Path:
        """Resolve `rel` inside the sandbox, or raise :class:`SandboxViolation`.

        Note this resolves against the *real* filesystem, so a symlink planted
        inside the sandbox that points out of it is rejected too.
        """
        rel = str(rel).strip().replace("\\", "/")
        # An absolute path keeps its root so the check below judges where it really
        # points. Stripping the slash on POSIX would move it inside the sandbox.
        if not Path(rel).is_absolute():
            rel = rel.lstrip("/")
        if not rel:
            raise SandboxViolation("empty path")

        candidate = (self.root / rel).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise SandboxViolation(
                f"path {rel!r} resolves to {candidate}, outside sandbox {self.root}"
            )
        if candidate.name in FORBIDDEN_NAMES or candidate.suffix.lower() in FORBIDDEN_SUFFIXES:
            raise SandboxViolation(f"path {rel!r} has a forbidden name/suffix")
        rel_posix = candidate.relative_to(self.root).as_posix() if candidate != self.root else ""
        if rel_posix and not in_globs(rel_posix, self.allow_globs):
            raise SandboxViolation(
                f"path {rel_posix!r} is outside this card's touch: "
                f"{', '.join(self.allow_globs) or '(none)'}")
        return candidate

    def is_inside(self, path: str | Path) -> bool:
        try:
            self.resolve(Path(path))
            return True
        except SandboxViolation:
            return False

    # -- io ----------------------------------------------------------------

    def write(self, rel: str, content: str) -> WriteRecord:
        target = self.resolve(rel)
        created = not target.exists()
        rel_posix = target.relative_to(self.root).as_posix()
        self._size_before_first_write(rel_posix)
        if rel_posix not in self._originals:
            try:
                self._originals[rel_posix] = target.read_text(encoding="utf-8")
            except OSError:
                self._originals[rel_posix] = None
        if self.write_transform is not None:
            original = target.read_text(encoding="utf-8") if target.exists() else None
            try:
                content = self.write_transform(rel_posix, content, original)
            except ValueError as exc:
                raise SandboxViolation(str(exc)) from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content if content.endswith("\n") else content + "\n"
        target.write_text(data, encoding="utf-8", newline="\n")
        return WriteRecord(
            path=target,
            rel=rel_posix,
            bytes_written=len(data.encode("utf-8")),
            created=created,
        )

    def read(self, rel: str) -> str:
        return self.resolve(rel).read_text(encoding="utf-8")

    def exists(self, rel: str) -> bool:
        try:
            return self.resolve(rel).exists()
        except SandboxViolation:
            return False

    def files(self, pattern: str = "**/*.py") -> list[Path]:
        out: list[Path] = []
        for p in self.root.glob(pattern):
            if not p.is_file():
                continue
            if "__pycache__" in p.parts or QUARANTINE in p.parts:
                continue
            rel = p.relative_to(self.root).as_posix()
            if not in_globs(rel, self.allow_globs):
                continue
            out.append(p)
        return sorted(out)

    def mark_sealed(self, rels: list[str]) -> None:
        """Record what these files hold now, at the moment a chunk sealed.

        WHY (project-i trial, 2026-11-15). Several chunks of one card
        often write the SAME file -- in repo mode a chunk owns its module plus
        every card test file. When a later chunk blocked, `revert` put those
        files back to their pre-run bytes, deleting the verified work of every
        chunk that had already sealed into them: 40 of 82 "nothing was built"
        attempts in the trial had at least one sealed chunk thrown away this
        way (project-b/t58: 4 of 7 chunks sealed, nothing kept).
        """
        for rel in rels:
            key = _norm_rel(rel)
            try:
                target = self.resolve(key)
            except SandboxViolation:
                continue
            try:
                self._sealed[key] = (target.read_text(encoding="utf-8")
                                     if target.exists() else None)
            except OSError:
                continue

    def is_sealed(self, rel: str) -> bool:
        """True when some chunk that owns `rel` has sealed in this run."""
        return _norm_rel(rel) in self._sealed

    def restore_sealed(self, rels: list[str]) -> list[str]:
        """Put files back to their bytes at the last seal, not the pre-run ones.

        Those bytes passed the gate, so they are also a state in which later
        chunks can run -- which is everything quarantine/revert exist to give.
        """
        restored: list[str] = []
        for rel in rels:
            key = _norm_rel(rel)
            if key not in self._sealed:
                continue
            content = self._sealed[key]
            try:
                target = self.resolve(key)
            except SandboxViolation:
                continue
            try:
                if content is None:
                    if target.exists():
                        target.unlink()
                else:
                    target.write_text(content, encoding="utf-8", newline="\n")
            except OSError:
                continue
            restored.append(key)
        return restored

    def revert(self, rels: list[str]) -> list[str]:
        """Restore files this project wrote to their pre-write bytes.

        Used when quarantine is disabled (a Kanban worktree): a blocked inner
        chunk must not leave a half-written module in the card's tree, and it
        must not invent a `_blocked/` folder the gate would then treat as
        out of scope.
        """
        restored: list[str] = []
        for rel in rels:
            key = _norm_rel(rel)
            if key not in self._originals:
                continue
            original = self._originals[key]
            try:
                target = self.resolve(key)
            except SandboxViolation:
                continue
            try:
                if original is None:
                    if target.exists():
                        target.unlink()
                else:
                    target.write_text(original, encoding="utf-8", newline="\n")
            except OSError:
                continue
            restored.append(key)
        return restored

    def quarantine(self, rels: list[str]) -> list[str]:
        """Move a blocked chunk's files into ``_blocked/``.

        When `quarantine_enabled` is False, this reverts instead of moving.

        WHY: validation runs pytest over the whole project, so a chunk that blocks
        leaves a file that fails at *collection* -- and collection errors abort the
        entire session. Every subsequent chunk then fails for a reason that has
        nothing to do with it, and the run dies from one bad chunk. Observed on
        run 1: chunk 2 could not have passed whatever it wrote.

        Moving rather than deleting keeps the evidence for `why <n>`.
        """
        if not self.quarantine_enabled:
            return self.revert(rels)
        moved: list[str] = []
        for rel in rels:
            try:
                src = self.resolve(rel)
            except SandboxViolation:
                continue
            if not src.exists():
                continue
            dest = self.root / QUARANTINE / src.relative_to(self.root)
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    dest.unlink()
                src.replace(dest)
            except OSError:
                # This tree lives under a synced folder, where a file being synced is
                # transiently locked and the move raises PermissionError. Losing a
                # sweep degrades the run -- the caller reports what actually moved
                # -- but letting it escape would take the whole run down over a
                # cleanup step, which is a far worse trade than a file left in
                # place for the next preflight to pick up.
                continue
            moved.append(rel)
        return moved

    def chunk_files(self, module: str) -> list[str]:
        """The files a chunk owns, derived the same way run_build names them.

        In-repo (`allow_globs` set) a chunk owns exactly its own file: the build
        stage writes one file there and the test file is its own planned chunk.
        Returning the native `tests/test_<stem>.py` pairing was the fourth place
        that convention leaked into repository mode, and the most confusing --
        it flowed into `owned`, which `run_validate` hands to pytest as the paths
        to run, so pytest was pointed at a file nobody had written:

            ERROR: file or directory not found: .../tests/test_kanban_db.py

        reported as exit 4 against a chunk that had built correctly.
        """
        if self.allow_globs:
            if self.atomic_chunk_files and _norm_rel(module) in self.atomic_chunk_files:
                base = list(self.atomic_chunk_files)
            else:
                base = [module]
            return base + [t for t in self.card_test_files() if t not in base]
        stem = Path(module).stem
        return [module, f"tests/test_{stem}.py"]

    def card_test_files(self) -> list[str]:
        """The concrete test files named in this card's touch globs.

        In-repo there is no `tests/` convention to derive a path from, and
        inventing one produced `tests/test_kanban_db.py` -- a file nobody wrote,
        which pytest then reported as `exit 4, file or directory not found`.
        The card already says where its tests live; this reads that instead of
        guessing. Wildcards are skipped: a glob names no single file.
        """
        own = [
            _norm_rel(g) for g in self.allow_globs
            if not any(ch in g for ch in "*?[") and self.profile.is_test_file(g)
        ]
        return own

    def read_only_tests(self) -> list[str]:
        """Spec tests the card verifies against but may not write.

        Kept OUT of `card_test_files`: that list is the set of files a chunk is told
        to write, and asking for a file outside `allow_globs` is refused by the jail
        (project-b/t03, 2026-10-19: 14 blocked attempts). They are only added
        to the pytest paths, so collection finds them.
        """
        own = set(self.card_test_files())
        return [t for t in self.verify_tests if t not in own]

    def related(self, rel: str) -> list[str]:
        """A file and its partner: a module with its test, a test with its module.

        Quarantining one without the other trades whatever was wrong with the module
        for a collection error in the orphaned test -- which is the exact failure
        quarantine exists to prevent, arrived at from the other direction.
        """
        rel = str(rel).replace("\\", "/").lstrip("./")
        name = Path(rel).name
        if rel.startswith("tests/") and name.startswith("test_"):
            return [rel, f"{name[len('test_'):]}"]
        return self.chunk_files(rel)

    def rel(self, path: Path) -> str:
        return Path(path).resolve().relative_to(self.root).as_posix()

    def snapshot(self, pattern: str | None = None, max_bytes: int = 32_000,
                 ref_max_bytes: int = 32_000) -> str:
        """The project's source, concatenated for a model prompt.

        Truncated hard: local context is 100000 tokens (~300 KB), and a prompt that overflows it
        comes back as an HTTP 400, not as a shorter answer.

        After the card's own files comes a READ-ONLY block: the spec tests the
        card verifies against (`read_only_tests`) and the `references` the
        caller extracted. Until 2026-11-08 neither was shown: project-j
        t02 and t04 were told "make test_item_lifecycle.py pass" and "read
        pure-contracts.md section lifecycle" with neither file in any prompt,
        so the model guessed the transition table and failed every build. The
        block has its own budget so a large spec cannot crowd out the files
        being edited.
        """
        out, used = [], 0
        paths = sorted({p for candidate in ((pattern,) if pattern is not None else self.profile.snapshot_patterns) for p in self.files(candidate)})
        for p in paths:
            body = p.read_text(encoding="utf-8", errors="replace")
            header = f"\n--- {self.rel(p)} ---\n"
            if used + len(header) + len(body) > max_bytes:
                out.append(f"{header}[truncated: {len(body)} bytes]\n")
                used += len(header) + 40
                continue
            out.append(header + body)
            used += len(header) + len(body)
        own = "".join(out) or "(no files yet)"
        return own + self._reference_text(ref_max_bytes)

    def _reference_text(self, max_bytes: int) -> str:
        """The read-only block `snapshot` appends; "" when there is nothing."""
        items: list[tuple[str, str]] = []
        for rel in self.read_only_tests():
            path = self.root / rel
            if path.is_file():
                items.append((f"{rel} (spec test: your code must make it pass)",
                              path.read_text(encoding="utf-8", errors="replace")))
        items.extend(self.references)
        if not items:
            return ""
        out = ["\n\n=== READ-ONLY REFERENCE: do NOT write these files. They define "
               "the exact behaviour, names and error strings required. ===\n"]
        used = 0
        for label, body in items:
            header = f"\n--- {label} ---\n"
            if used + len(header) + len(body) > max_bytes:
                room = max(0, max_bytes - used - len(header) - 60)
                out.append(f"{header}{body[:room]}\n[truncated: {len(body)} bytes total]\n")
                used = max_bytes
                continue
            out.append(header + body)
            used += len(header) + len(body)
        return "".join(out)

    def reset(self) -> None:
        """Delete everything in this project. Only reachable from an explicit command."""
        if self.root.exists():
            shutil.rmtree(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "tests").mkdir(exist_ok=True)
