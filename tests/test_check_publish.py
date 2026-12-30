import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "check_publish.py"
BAD = "C:" + "\\Users\\" + "jsmith" + "\\docs"


def git(repo, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Test Dev", "-c", "user.email=dev@example.com",
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, message, files=None, remove=()):
    for name, text in (files or {}).items():
        (repo / name).write_text(text, encoding="utf-8")
    for name in remove:
        (repo / name).unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)


def check(repo, *args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=repo,
                          capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    return tmp_path


def test_clean_repo_has_no_problems(repo):
    commit(repo, "add file", {"a.txt": "hello\n"})
    r = check(repo)
    assert r.returncode == 0, r.stdout
    assert r.stdout.strip() == "0 problem(s)"


def test_bad_path_in_commit_message_is_found(repo):
    commit(repo, "note " + BAD, {"a.txt": "hello\n"})
    r = check(repo)
    assert r.returncode == 1
    assert "commit " in r.stdout and "user-profile-path" in r.stdout
    assert r.stdout.strip().endswith("1 problem(s)")


def test_bad_path_in_removed_file_version_is_found(repo):
    commit(repo, "add", {"keep.txt": "ok\n", "b.txt": "p = '" + BAD + "'\n"})
    commit(repo, "remove", remove=["b.txt"])
    r = check(repo)
    assert r.returncode == 1
    assert "b.txt: user-profile-path" in r.stdout


def test_new_parentless_commit_of_clean_tree_is_clean(repo):
    commit(repo, "first " + BAD, {"keep.txt": "ok\n", "b.txt": "p = '" + BAD + "'\n"})
    commit(repo, "remove", remove=["b.txt"])
    assert check(repo).returncode == 1
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    new = git(repo, "commit-tree", tree, "-m", "Initial commit")
    git(repo, "branch", "publish", new)
    r = check(repo, "publish")
    assert r.returncode == 0, r.stdout
    assert r.stdout.strip() == "0 problem(s)"


def test_unknown_ref_exits_2(repo):
    commit(repo, "add file", {"a.txt": "hello\n"})
    r = check(repo, "no-such-ref")
    assert r.returncode == 2
    assert "git failed" in r.stderr
