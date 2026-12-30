"""``millterminal doctor``: read-only checks of the local setup.

Never loads a model and never generates text: it only reads ``/models`` and,
when the server is LM Studio, ``/api/v0/models``.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

MIN_CONTEXT = 8192
_DEFAULT_ENDPOINT = "http://localhost:1234/v1"
_TIMEOUT_S = 5


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _line(status: str, name: str, detail: str, fix: str = "") -> tuple[str, str]:
    text = f"{status:<4} {name}: {detail}"
    if fix:
        text += f" Fix: {fix}"
    return status, text


def _configured_model(env) -> str:
    wanted = (env.get("LLT_MODEL") or "").strip()
    if wanted:
        return wanted
    from llt.config import Roster

    roster = Roster.load()
    models = roster.distinct_models()
    return models[0] if models else ""


def _state_dir(env) -> Path:
    from llt.user_paths import resolve_paths

    paths = resolve_paths(sys.platform, dict(env), str(Path.home()))
    return Path(paths["db"]).parent


def check(env=None, endpoint: str | None = None, model: str | None = None):
    env = os.environ if env is None else env
    base = (endpoint or env.get("LOCAL_LLM_ENDPOINT") or _DEFAULT_ENDPOINT).rstrip("/")
    out = []

    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) >= (3, 11):
        out.append(_line("ok", "python", ver))
    else:
        out.append(_line("fail", "python", ver, "install Python 3.11 or later."))

    ids = None
    try:
        data = _get_json(base + "/models")
        ids = [str(m.get("id")) for m in (data.get("data") or []) if isinstance(m, dict)]
        out.append(_line("ok", "server", f"reachable at {base}"))
    except (urllib.error.URLError, OSError, ValueError, AttributeError) as exc:
        out.append(_line("fail", "server", f"not reachable at {base} ({type(exc).__name__}).",
                         "start your local model server or set LOCAL_LLM_ENDPOINT."))

    try:
        wanted = model or _configured_model(env)
    except Exception as exc:  # a broken roster must not hide the other checks
        wanted = ""
        out.append(_line("fail", "model", f"cannot read the roster ({type(exc).__name__}).",
                         "fix or delete your roster.json, or set LLT_MODEL."))
    if wanted:
        if ids is None:
            out.append(_line("warn", "model", f"{wanted} not checked, server unreachable."))
        elif wanted in ids:
            out.append(_line("ok", "model", f"{wanted} is listed"))
        else:
            out.append(_line("fail", "model", f"{wanted} is not listed by /models.",
                             "download that model in your server or set LLT_MODEL to a listed id."))

    root = base[:-3] if base.endswith("/v1") else base
    ctx_name = "context"
    if ids is None:
        out.append(_line("warn", ctx_name, "could not be read, server unreachable."))
    else:
        try:
            info = _get_json(root + "/api/v0/models")
            rows = [m for m in (info.get("data") or []) if isinstance(m, dict)]
            row = next((m for m in rows if m.get("id") == wanted), None)
            size = None
            if row is not None:
                size = row.get("loaded_context_length") or row.get("max_context_length")
            if not isinstance(size, int):
                out.append(_line("warn", ctx_name, "could not be read for this model."))
            elif size < MIN_CONTEXT:
                out.append(_line("fail", ctx_name, f"{size} tokens is below {MIN_CONTEXT}.",
                                 f"load the model with a context of at least {MIN_CONTEXT}."))
            else:
                out.append(_line("ok", ctx_name, f"{size} tokens"))
        except (urllib.error.URLError, OSError, ValueError, AttributeError):
            out.append(_line("warn", ctx_name,
                             "could not be read, this server has no LM Studio /api/v0/models route."))

    folder = None
    try:
        folder = _state_dir(env)
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".doctor_probe"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        out.append(_line("ok", "state", f"{folder} is writable"))
    except OSError as exc:
        out.append(_line("fail", "state", f"{folder} is not writable ({type(exc).__name__}).",
                         "set MILLTERMINAL_HOME to a folder you can write to."))
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="millterminal doctor",
                                 description="Check the local setup (read-only).")
    ap.add_argument("--endpoint", help="server base URL (default: LOCAL_LLM_ENDPOINT)")
    ap.add_argument("--model", help="model id to look for (default: LLT_MODEL or roster)")
    args = ap.parse_args(argv)
    results = check(endpoint=args.endpoint, model=args.model)
    for _, text in results:
        print(text)
    return 1 if any(s == "fail" for s, _ in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
