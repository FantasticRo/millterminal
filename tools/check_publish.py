"""Check that everything a push would publish is clean: commit messages and every file version.

Usage: python tools/check_publish.py [REF]      exit 0 clean, 1 problems found, 2 git failed
Run it from inside the repository to check (the current directory is used).
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from test_repo_hygiene import scan_files  # noqa: E402


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True).stdout


def scan_history(repo, ref="HEAD"):
    """Problems as (where, rule, detail) for every commit reachable from ref."""
    items = []
    for sha in _git(repo, "rev-list", ref).decode().split():
        text = _git(repo, "show", "-s", "--format=%B", sha).decode("utf-8", "ignore")
        items.append(("commit " + sha[:7], text))
    for line in _git(repo, "rev-list", "--objects", ref).decode("utf-8", "ignore").splitlines():
        sha, _, path = line.partition(" ")
        if path and _git(repo, "cat-file", "-t", sha).strip() == b"blob":
            items.append((path, _git(repo, "cat-file", "blob", sha).decode("utf-8", "ignore")))
    return scan_files(items)


def main(argv):
    try:
        problems = scan_history(Path.cwd(), argv[0] if argv else "HEAD")
    except (subprocess.CalledProcessError, OSError) as exc:
        detail = getattr(exc, "stderr", None)
        detail = detail.decode("utf-8", "ignore").strip() if detail else str(exc)
        print("git failed: %s" % detail, file=sys.stderr)
        return 2
    for p in problems:
        print("%s: %s: %s" % p)
    print("%d problem(s)" % len(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
