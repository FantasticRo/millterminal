"""config.py takes its paths from llt.user_paths and creates nothing on import."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from llt.user_paths import resolve_paths

REPO = Path(__file__).resolve().parents[1]

_PROBE = (
    "import llt.config as c; "
    "print(c.ROSTER_PATH); print(c.WORKSPACE); print(c.STATE_DB); print(c.RUN_LOG_DIR)"
)


def _run(env):
    out = subprocess.run(
        [sys.executable, "-c", _PROBE], cwd=REPO, env=env,
        capture_output=True, text=True, check=True,
    ).stdout.split("\n")
    return [Path(x) for x in out[:4]]


def test_paths_come_from_user_paths_and_import_creates_nothing(tmp_path):
    import os
    home = tmp_path / "base"
    env = {k: v for k, v in os.environ.items() if not k.startswith("LLT_")}
    env["MILLTERMINAL_HOME"] = str(home)
    got = _run(env)
    want = resolve_paths(sys.platform, {"MILLTERMINAL_HOME": str(home)}, str(tmp_path))
    assert got == [Path(want[k]) for k in ("roster", "workspace", "db", "logs")]
    assert not home.exists()


def test_llt_overrides_are_honoured(tmp_path):
    import os
    env = {k: v for k, v in os.environ.items() if not k.startswith("LLT_")}
    env["MILLTERMINAL_HOME"] = str(tmp_path / "b")
    env["LLT_DB"] = str(tmp_path / "other.db")
    assert _run(env)[2] == tmp_path / "other.db"
