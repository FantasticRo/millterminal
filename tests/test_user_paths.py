"""Spec for llt.user_paths.resolve_paths."""
import pytest

from llt.user_paths import resolve_paths


def under(base):
    return {"roster": base + "/roster.json", "workspace": base + "/workspace",
            "db": base + "/state.db", "logs": base + "/logs"}


@pytest.mark.parametrize("platform, env, home, base", [
    ("win32", {"LOCALAPPDATA": "D:\\Data\\"}, "C:/h", "D:/Data/millterminal"),
    ("win32", {}, "C:\\h", "C:/h/AppData/Local/millterminal"),
    ("win32", {"LOCALAPPDATA": "", "XDG_DATA_HOME": "/x"}, "C:/h", "C:/h/AppData/Local/millterminal"),
    ("darwin", {"XDG_DATA_HOME": "/x", "LOCALAPPDATA": "/y"}, "/Users/me/", "/Users/me/Library/Application Support/millterminal"),
    ("linux", {"XDG_DATA_HOME": "/x/"}, "/home/me", "/x/millterminal"),
    ("linux", {"XDG_DATA_HOME": ""}, "/home/me", "/home/me/.local/share/millterminal"),
    ("freebsd14", {"LOCALAPPDATA": "/y"}, "/home/me", "/home/me/.local/share/millterminal"),
    ("win32", {"MILLTERMINAL_HOME": "E:\\mt\\", "LOCALAPPDATA": "D:/Data"}, "C:/h", "E:/mt"),
    ("linux", {"MILLTERMINAL_HOME": "", "XDG_DATA_HOME": "/x"}, "/home/me", "/x/millterminal"),
])
def test_base_folder(platform, env, home, base):
    assert resolve_paths(platform, env, home) == under(base)


@pytest.mark.parametrize("name, key", [
    ("LLT_ROSTER", "roster"), ("LLT_WORKSPACE", "workspace"), ("LLT_DB", "db"), ("LLT_LOGS", "logs")])
def test_each_override_changes_only_its_own_path(name, key):
    want = under("/x/millterminal")
    want[key] = "Z:\\own\\"
    assert resolve_paths("linux", {"XDG_DATA_HOME": "/x", name: "Z:\\own\\"}, "/h") == want
    assert resolve_paths("linux", {"XDG_DATA_HOME": "/x", name: ""}, "/h") == under("/x/millterminal")
