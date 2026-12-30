"""Repo hygiene: no personal data, secrets or private artifacts in tracked files."""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

_PLACEHOLDER_USERS = {
    "public", "default", "all users", "user", "username", "you", "me", "name",
    "example", "your-name", "yourname", "youruser", "someone", "runner",
    "appdata", "x", "foo", "bar", "test", "tester", "alice", "bob", "home",
}
_WIN_PROFILE = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+([^\\/\s\"'<>{}$%*:]+)", re.I)
_UNIX_PROFILE = re.compile(r"(?<![\w.])/(?:home|Users)/([^/\s\"'<>{}$%*:]+)")
# The private project folder name as a whole word or path part; the engine's
# kept public error class name that embeds it is not the private folder.
_FORBIDDEN_WORDS = re.compile(
    "(?<![A-Za-z])(?:" + "|".join(["One" + "Drive", "Local" + "LLM"]) + ")(?![A-Za-z])", re.I
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")
_ALLOWED_EMAIL_DOMAINS = ("example.com", "example.org")
_KEY_SHAPES = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
]
_PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")
_BAD_SUFFIXES = (".db", ".sqlite", ".log", ".env", ".pem", ".key", ".bak")


def _bad_profile(text):
    for rx in (_WIN_PROFILE, _UNIX_PROFILE):
        for m in rx.finditer(text):
            if m.group(1).lower() not in _PLACEHOLDER_USERS:
                return m.group(0)
    return None


def scan_files(files):
    """files: iterable of (name, text). Returns a list of (name, rule, detail)."""
    problems = []
    for name, text in files:
        base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base.endswith(_BAD_SUFFIXES) or base == ".env" or base.startswith(".env."):
            problems.append((name, "forbidden-file", base))
        hit = _bad_profile(text)
        if hit:
            problems.append((name, "user-profile-path", hit))
        m = _FORBIDDEN_WORDS.search(text)
        if m:
            problems.append((name, "forbidden-word", m.group(0)))
        for m in _EMAIL.finditer(text):
            dom = m.group(1).lower()
            if not (dom in _ALLOWED_EMAIL_DOMAINS or dom.endswith(".invalid")):
                problems.append((name, "email", m.group(0)))
                break
        for rx in _KEY_SHAPES:
            m = rx.search(text)
            if m:
                problems.append((name, "api-key", m.group(0)[:8] + "..."))
                break
        if _PRIVATE_KEY.search(text):
            problems.append((name, "private-key", "header"))
    return problems


def _rules(name, text):
    return {p[1] for p in scan_files([(name, text)])}


_CLEAN = "src/a.py", "print('hello')\n# mail dev@example.com or a@b.invalid\n"

_BAD = [
    ("user-profile-path", "a.py", "p = 'C:" + "\\Users\\" + "jsmith" + "\\docs'"),
    ("user-profile-path", "a.py", "p = 'D:/Users/" + "jsmith" + "/docs'"),
    ("user-profile-path", "a.py", "p = '/home/" + "jsmith" + "/x'"),
    ("user-profile-path", "a.py", "p = '/Users/" + "jsmith" + "/x'"),
    ("forbidden-word", "a.md", "see the One" + "Drive folder"),
    ("forbidden-word", "a.md", "in Local" + "LLM kanban"),
    ("forbidden-word", "a.md", "C:\\Local" + "LLM\\x"),
    ("email", "a.md", "contact " + "jsmith" + "@" + "gmail.com"),
    ("api-key", "a.py", "k = 'sk-" + "A1b2C3d4E5f6G7h8I9j0K1'"),
    ("api-key", "a.py", "k = 'gh" + "p_" + "A" * 36 + "'"),
    ("api-key", "a.py", "k = 'AK" + "IA" + "ABCDEFGHIJKLMNOP'"),
    ("api-key", "a.py", "k = 'AI" + "za" + "A" * 35 + "'"),
    ("private-key", "a.txt", "-----" + "BEGIN RSA PRIVATE" + " KEY-----"),
    ("private-key", "a.txt", "-----" + "BEGIN PRIVATE" + " KEY-----"),
    ("forbidden-file", "data/x.db", "x"),
    ("forbidden-file", "x.sqlite", "x"),
    ("forbidden-file", "run.log", "x"),
    ("forbidden-file", ".env", "x"),
    ("forbidden-file", "cfg/.env", "x"),
    ("forbidden-file", "k.pem", "x"),
    ("forbidden-file", "k.key", "x"),
    ("forbidden-file", "a.py.bak", "x"),
]


@pytest.mark.parametrize("rule,name,text", _BAD)
def test_rule_catches_bad_sample(rule, name, text):
    assert rule in _rules(name, text)


@pytest.mark.parametrize("text", [
    "C:\\Users\\Public\\x",
    "/home/user/x",
    "C:\\Users\\<name>\\x",
    "mail me at a@example.org",
    "x@host.invalid",
    "sk-short",
    "raise " + "Local" + "LLM" + "Error('x')",
    "-----BEGIN CERTIFICATE-----",
])
def test_scan_accepts_clean_samples(text):
    assert scan_files([("a.txt", text)]) == []


def test_scan_accepts_clean_file():
    assert scan_files([_CLEAN]) == []


def test_tracked_files_are_clean():
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode("utf-8")
    names = [n for n in out.split("\0") if n]
    assert names
    files = []
    for n in names:
        p = ROOT / n
        if not p.is_file():
            continue
        files.append((n, p.read_bytes().decode("utf-8", errors="ignore")))
    problems = scan_files(files)
    assert not problems, "\n".join("%s: %s: %s" % p for p in problems[:50])
