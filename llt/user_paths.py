"""Per-user directory resolution."""


def _clean(value):
    return str(value).replace("\\", "/").rstrip("/")


def resolve_paths(platform, env, home):
    env = env or {}

    def get(name):
        value = env.get(name)
        return value if value else None

    home_dir = _clean(home)
    if get("MILLTERMINAL_HOME"):
        base = _clean(get("MILLTERMINAL_HOME"))
    elif platform == "win32":
        root = get("LOCALAPPDATA") or home_dir + "/AppData/Local"
        base = _clean(root) + "/millterminal"
    elif platform == "darwin":
        base = home_dir + "/Library/Application Support/millterminal"
    else:
        root = get("XDG_DATA_HOME") or home_dir + "/.local/share"
        base = _clean(root) + "/millterminal"

    result = {
        "roster": base + "/roster.json",
        "workspace": base + "/workspace",
        "db": base + "/state.db",
        "logs": base + "/logs",
    }
    for name, key in (("LLT_ROSTER", "roster"), ("LLT_WORKSPACE", "workspace"),
                      ("LLT_DB", "db"), ("LLT_LOGS", "logs")):
        if get(name):
            result[key] = env[name]
    return result
