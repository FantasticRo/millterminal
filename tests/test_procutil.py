"""Regression tests for llt.procutil.run_bounded tree kill on Windows.

A timed-out child that spawns a grandchild inheriting stdout/stderr must return
promptly and terminate the grandchild, rather than blocking forever on an open
pipe (e.g. dotnet test -> vstest.console -> testhost.net48.exe).
"""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from llt.procutil import run_bounded


def test_run_bounded_returns_promptly_when_grandchild_holds_stdout(tmp_path):
    code = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "time.sleep(60)\n"
    )
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded([sys.executable, "-c", code], cwd=str(tmp_path), timeout_s=2)
    elapsed = time.monotonic() - started
    assert elapsed < 20, f"run_bounded took {elapsed:.1f}s instead of killing tree"


def test_run_bounded_kills_grandchild_before_it_writes_marker(tmp_path):
    marker = tmp_path / "grandchild_survived.txt"
    grandchild = (
        f"import pathlib, time; time.sleep(4); "
        f"pathlib.Path({str(marker)!r}).write_text('alive', encoding='utf-8')"
    )
    code = (
        f"import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
        f"time.sleep(60)\n"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded([sys.executable, "-c", code], cwd=str(tmp_path), timeout_s=1)
    time.sleep(5)
    assert not marker.exists(), "grandchild survived timeout and wrote marker"
