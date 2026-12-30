"""Contract test: the engine surface kanban uses.

Checks symbols, constructor arguments, members and chunk fields of the `llt`
package, imported directly.
"""
from __future__ import annotations

import dataclasses
import importlib
import inspect
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Callable, Dict, List, Sequence

SYMBOLS: Dict[str, Sequence[str]] = {
    "llt.config": ("Contract", "Roster", "StageSpec"),
    "llt.engine": ("Engine",),
    "llt.state": ("Store", "Chunk"),
    "llt.sandbox": ("Project", "SandboxViolation", "in_globs"),
    "llt.stages": ("InfeasibleGoal", "BUILD_SYSTEM", "_first_party_names", "_fabrication_scan"),
    "llt.lang": ("PYTHON_PROFILE", "CSHARP_PROFILE", "WEB_PROFILE", "detect_profile"),
    "llt.lang_detect": ("is_test_path",),
    "llt.lang_csharp": ("CSHARP_TEST_TIMEOUT_S", "resolve_dotnet_exe"),
    "llt.backend": ("resolve_default_backend",),
    "llt.stream_backend": ("StreamBackend",),
    "llt.llm": ("LLMResult", "LocalLLMError", "parse_json", "_budget"),
    "llt.procutil": ("run_bounded",),
    "llt.progress": ("parse_score",),
    "llt.brace_spans": ("brace_symbol_spans",),
    "llt.bit_replay_stats": ("wilson",),
    "llt.taint_guard": ("is_unimplemented_stub_source", "scan_nonpython_secret_returns"),
}

# (module, class, attribute) that must exist on the class.
ATTRS = (
    ("llt.config", "Contract", "from_dict"),
    ("llt.config", "Roster", "load"),
)

CTOR_ARGS: Dict[tuple, Sequence[str]] = {
    ("llt.engine", "Engine"): (
        "roster", "store", "listener", "plan_prompt", "max_chunks",
        "keep_paths", "fixed_plan", "backend"),
    ("llt.sandbox", "Project"): (
        "name", "root", "direct", "allow_globs", "verify_tests", "references",
        "profile", "quarantine_enabled", "write_transform", "splice_targets",
        "atomic_chunk_files", "auto_patch_min_bytes"),
    ("llt.state", "Store"): ("path",),
}

MEMBERS: Dict[tuple, Sequence[str]] = {
    ("llt.engine", "Engine"): ("start", "start_loop", "shutdown"),
    ("llt.state", "Store"): ("progress", "chunks"),
}

CHUNK_FIELDS = ("idx", "name", "module", "status", "attempts", "last_error")

REPO_ROOT = Path(__file__).resolve().parent.parent


def _default_load(name: str):
    return importlib.import_module(name)


def missing_contract(load: Callable[[str], object] = _default_load) -> List[str]:
    """Return a sorted list of contract names the loaded engine lacks."""
    missing: set = set()
    mods: Dict[str, object] = {}

    def mod(name: str):
        if name not in mods:
            try:
                mods[name] = load(name)
            except Exception:
                mods[name] = None
        return mods[name]

    for modname, names in SYMBOLS.items():
        m = mod(modname)
        for n in names:
            if m is None or not hasattr(m, n):
                missing.add(f"{modname}.{n}")

    def cls(modname: str, cname: str):
        m = mod(modname)
        return getattr(m, cname, None) if m is not None else None

    for modname, cname, attr in ATTRS:
        c = cls(modname, cname)
        if c is not None and not hasattr(c, attr):
            missing.add(f"{modname}.{cname}.{attr}")

    for (modname, cname), args in CTOR_ARGS.items():
        c = cls(modname, cname)
        if c is None:
            continue
        try:
            params = inspect.signature(c).parameters
        except (TypeError, ValueError):
            params = {}
        for a in args:
            if a not in params:
                missing.add(f"{modname}.{cname}({a})")

    for (modname, cname), names in MEMBERS.items():
        c = cls(modname, cname)
        if c is None:
            continue
        for n in names:
            if not hasattr(c, n):
                missing.add(f"{modname}.{cname}.{n}")

    eng = cls("llt.engine", "Engine")
    if eng is not None and hasattr(eng, "shutdown"):
        try:
            if "free_vram" not in inspect.signature(eng.shutdown).parameters:
                missing.add("llt.engine.Engine.shutdown(free_vram)")
        except (TypeError, ValueError):
            missing.add("llt.engine.Engine.shutdown(free_vram)")

    chunk = cls("llt.state", "Chunk")
    if chunk is not None:
        if dataclasses.is_dataclass(chunk):
            have = {f.name for f in dataclasses.fields(chunk)}
        else:
            have = set(getattr(chunk, "__annotations__", {}))
        for f in CHUNK_FIELDS:
            if f not in have and not hasattr(chunk, f):
                missing.add(f"llt.state.Chunk.{f}")

    return sorted(missing)


def test_current_engine_meets_contract():
    assert missing_contract() == []


def test_missing_engine_class_is_reported():
    real = _default_load

    class _NoEngine:
        def __getattr__(self, name):
            raise AttributeError(name)

    def load(name: str):
        return _NoEngine() if name == "llt.engine" else real(name)

    out = missing_contract(load)
    assert "llt.engine.Engine" in out
    assert out == sorted(out)


def test_engine_imports_without_tools_or_kanban():
    code = textwrap.dedent(
        """
        import sys
        sys.path.insert(0, sys.argv[1])
        BLOCKED = ("tools", "kanban")

        class Blocker:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in BLOCKED:
                    raise ImportError("blocked: " + name)
                return None

        sys.meta_path.insert(0, Blocker())
        for blocked in BLOCKED:
            try:
                __import__(blocked)
            except ImportError:
                pass
            else:
                raise SystemExit("blocker did not work for " + blocked)
        import llt.engine
        assert hasattr(llt.engine, "Engine")
        loaded = [m for m in sys.modules if m.split(".")[0] in BLOCKED]
        assert not loaded, loaded
        print("ok")
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(REPO_ROOT)],
        capture_output=True, text=True, timeout=120, cwd=str(REPO_ROOT),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("ok")
