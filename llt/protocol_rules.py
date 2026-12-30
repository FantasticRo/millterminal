"""Process protocol rules for LocalMill."""

_REQUIRED_PROTOCOL = 1


def _is_text(value):
    return isinstance(value, str) and value.strip() != ""


def _escapes(entry):
    parts = entry.replace("\\", "/").split("/")
    return entry.startswith(("/", "\\")) or entry[1:2] == ":" or ".." in parts


def _previous_errors(previous):
    if not isinstance(previous, dict):
        return ["previous must be an object"]
    errors = []
    if not isinstance(previous.get("summary", ""), str):
        errors.append("previous.summary must be a string")
    draft = previous.get("draft", {})
    ok = isinstance(draft, dict)
    if ok:
        files, failing = draft.get("files", {}), draft.get("failing", [])
        ok = (isinstance(files, dict)
              and all(k.strip() and not _escapes(k) and isinstance(v, str) for k, v in files.items())
              and isinstance(draft.get("review", ""), str)
              and isinstance(failing, list) and all(isinstance(x, str) for x in failing)
              and all(type(draft.get(k, 0)) is int for k in ("passed", "total")))
    if not ok:
        errors.append("previous.draft is not valid")
    return errors


def validate_request(obj):
    if not isinstance(obj, dict):
        return ["request must be an object"]

    errors = []

    protocol = obj.get("protocol")
    if type(protocol) is not int or protocol != _REQUIRED_PROTOCOL:
        errors.append("protocol must be 1")

    goal = obj.get("goal")
    if not _is_text(goal):
        errors.append("goal must be a non-empty string")

    worktree = obj.get("worktree")
    if not _is_text(worktree):
        errors.append("worktree must be a non-empty string")

    allowed_files = obj.get("allowed_files")
    allowed_ok = isinstance(allowed_files, list) and len(allowed_files) > 0 and all(
        isinstance(entry, str) and entry.strip() != "" for entry in allowed_files
    )
    if not allowed_ok:
        errors.append("allowed_files must be a non-empty list of strings")

    if allowed_ok:
        for entry in allowed_files:
            parts = entry.replace("\\", "/").split("/")
            if entry.startswith("/") or entry.startswith("\\") or (len(entry) > 1 and entry[1] == ":") or ".." in parts:
                errors.append("allowed_files entry escapes the worktree: " + entry)

    for key in ("read_only_tests", "verify"):
        if key in obj:
            value = obj[key]
            if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() != "" for item in value):
                errors.append(key + " must be a list of strings")

    model = obj.get("model")
    if model is not None and not _is_text(model):
        errors.append("model must be a non-empty string")

    if "previous" in obj:
        errors.extend(_previous_errors(obj["previous"]))

    for key in sorted(k for k in obj if k not in (
        "protocol", "goal", "worktree", "allowed_files",
        "read_only_tests", "verify", "model", "previous",
    )):
        errors.append("unknown field: " + key)

    return errors


def final_status(cancelled, unavailable, infeasible, sealed, blocked):
    if cancelled:
        return "cancelled"
    if unavailable:
        return "unavailable"
    if infeasible:
        return "infeasible"
    if sealed is not None and sealed > 0 and blocked == 0:
        return "succeeded"
    return "failed"
