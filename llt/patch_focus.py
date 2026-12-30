"""Pure large-module symbol selector and focused patch context renderer."""
import re


def _ordered(spans):
    return sorted(spans, key=lambda n: (int(spans[n][0]), int(spans[n][1]), n))


def select_patch_focus_symbols(spans, query_text, neighbor_radius=1, max_symbols=8):
    cap = int(max_symbols)
    if cap < 1 or not spans:
        return []
    ordered = _ordered(spans)
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", query_text or ""))
    matched = [i for i, n in enumerate(ordered)
               if n in words or n.split(".")[-1] in words]
    if not matched:
        return []
    chosen = set()
    for i in matched:
        if len(chosen) >= cap:
            break
        chosen.add(i)
    for d in range(1, max(0, int(neighbor_radius)) + 1):
        for i in matched:
            for j in (i - d, i + d):
                if len(chosen) < cap and 0 <= j < len(ordered):
                    chosen.add(j)
    return [ordered[i] for i in sorted(chosen)]


def render_focused_patch_context(source, spans, focus_symbols, threshold_bytes=16384):
    src = source or ""
    lines = src.splitlines()
    valid = [n for n in (focus_symbols or []) if spans and n in spans]
    if len(src.encode("utf-8")) < int(threshold_bytes) or not valid:
        return "\n".join(f"{i:4d}| {ln}" for i, ln in enumerate(lines, 1))
    ordered = _ordered(spans)
    index = ["SYMBOL INDEX:"]
    for n in ordered:
        s, e = int(spans[n][0]), int(spans[n][1])
        first = lines[s - 1].strip() if 1 <= s <= len(lines) else ""
        index.append(f"  {n} (L{s}-L{e}): {first[:100]}")
    ranges = []
    first_start = int(spans[ordered[0]][0])
    if first_start > 1:
        hdr_end = min(first_start - 1, 60, len(lines))
        if hdr_end >= 1:
            ranges.append((1, hdr_end))
    for n in valid:
        s = max(1, int(spans[n][0]))
        e = min(len(lines), int(spans[n][1]))
        if s <= e:
            ranges.append((s, e))
    ranges.sort()
    merged = []
    for s, e in ranges:
        if merged and s <= merged[-1][1] + 2:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    out = ["FOCUSED SOURCE:"]
    prev = 0
    for s, e in merged:
        if s - prev - 1 > 0:
            out.append(f"  ... [{s - prev - 1} lines omitted] ...")
        for k in range(s, e + 1):
            out.append(f"{k:4d}| {lines[k - 1]}")
        prev = e
    if len(lines) - prev > 0:
        out.append(f"  ... [{len(lines) - prev} lines omitted] ...")
    return "\n".join(index) + "\n\n" + "\n".join(out)
