"""Pure delimiter prefill, stop sequences, and stream repetition guard."""

from .patch_guards import detect_patch_stream_runaway

DEFAULT_STOPS = (
    "=== END ===",
    "</arg_value>",
    "</tool_call>",
    "<|eot_id|>",
    "<|end_of_text|>",
)


def build_prefill_and_stops(expect, is_splice=False, is_patch=False) -> dict:
    if is_splice:
        return {"prefill": "", "stops": list(DEFAULT_STOPS[1:])}
    if is_patch:
        return {"prefill": "<<<<<<< SEARCH\n", "stops": list(DEFAULT_STOPS[1:])}
    clean = []
    for entry in expect or []:
        if entry is None:
            continue
        s = str(entry).strip().replace("\\", "/")
        if s:
            clean.append(s)
    prefill = f"=== FILE: {clean[0]} ===\n" if len(clean) == 1 else ""
    return {"prefill": prefill, "stops": list(DEFAULT_STOPS)}


def detect_stream_runaway(text: str, window: int = 80, min_repeats: int = 4,
                          require_delimiter_within: int = 0) -> str:
    buf = text or ""
    req = int(require_delimiter_within)
    if req > 0 and len(buf) >= req:
        head = buf[:req]
        if "===" not in head and "<<<<<" not in head and chr(96) * 3 not in head:
            return "prose runaway without delimiter"
    if "<<<<<" in buf:
        patch_reason = detect_patch_stream_runaway(buf)
        if patch_reason:
            return patch_reason
    if window < 20 or min_repeats < 2 or len(buf) < window * min_repeats:
        return ""
    tail_chunk = buf[-window:]
    if not tail_chunk.strip():
        return "whitespace runaway"
    if buf[-(window * min_repeats):] == tail_chunk * min_repeats:
        return f"repeated {window}-char block {min_repeats}x"
    lines = [ln.strip() for ln in buf.split("\n") if len(ln.strip()) >= 16]
    if len(lines) >= min_repeats and len(set(lines[-min_repeats:])) == 1:
        return f"repeated identical line {min_repeats}x"
    return ""
