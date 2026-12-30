"""Run a child with a timeout that kills its whole tree and never blocks on a pipe.

Mirrors kanban/procutil.py so LocalMill stays self-contained: on Windows
`subprocess.run(capture_output=True, timeout=T)` kills only the direct child;
surviving grandchildren (dotnet test -> vstest.console -> testhost.net48.exe)
keep the stdout/stderr pipes open and block the post-kill read indefinitely.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence


def _kill_tree(pid: int) -> None:
    """Kill a process and every descendant. Windows needs taskkill /T."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=30,
        )
    else:
        try:
            os.killpg(pid, 9)
        except OSError:
            pass


def run_bounded(
    argv: Sequence[str],
    cwd: str | None = None,
    timeout_s: float = 60,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``argv`` with temp-file capture and process-tree kill on timeout."""
    kw: dict[str, object] = {}
    if os.name != "nt":
        kw["start_new_session"] = True
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(env) if env is not None else None,
            stdout=out,
            stderr=err,
            stdin=subprocess.DEVNULL,
            shell=False,
            **kw,
        )
        try:
            rc = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(
            list(argv),
            rc,
            out.read().decode("utf-8", errors="replace"),
            err.read().decode("utf-8", errors="replace"),
        )
