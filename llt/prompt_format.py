"""Pre-closed prompt formats for models whose thinking channel can be skipped.

Supports Gemma 4 and Flint through raw completion prompts.
"""
import re

_JSON_SUFFIX = "\n\nOutput ONLY valid JSON. No markdown code fences, no prose."


def gemma4_preclosed_prompt(system, prompt, want_json=False):
    """Render Gemma 4 chat turns and start after an empty thought channel."""
    system_text = "<|think|>"
    if system:
        system_text += "\n" + system
    user_text = prompt or ""
    if want_json:
        user_text += _JSON_SUFFIX
    return (
        "<bos><|turn>system\n" + system_text + "<turn|>\n"
        "<|turn>user\n" + user_text + "<turn|>\n"
        "<|turn>model\n<|channel>thought\n<channel|>"
    )


# Special tokens Flint's chat template neutralises inside message text, so a
# prompt containing one cannot open a fake turn on the raw completion path.
_FLINT_ESCAPES = (
    ("\x00", ""), ("<think>", ""), ("</think>", ""),
    ("<|begin_of_text|>", "&lt;|begin_of_text|&gt;"),
    ("<|end_of_text|>", "&lt;|end_of_text|&gt;"),
    ("<|system|>", "&lt;|system|&gt;"), ("<|developer|>", "&lt;|developer|&gt;"),
    ("<|user|>", "&lt;|user|&gt;"), ("<|assistant|>", "&lt;|assistant|&gt;"),
    ("<|observation|>", "&lt;|observation|&gt;"),
)

# Role markers stop a completion that would otherwise write the next turn.
FLINT_STOP = ["<|user|>", "<|observation|>", "<|system|>", "<|end_of_text|>"]


def _flint_text(text):
    for old, new in _FLINT_ESCAPES:
        text = text.replace(old, new)
    return text


def flint_preclosed_prompt(system, prompt, want_json=False):
    """Render Flint chat turns and start after an empty ``<think></think>``."""
    user_text = _flint_text(prompt or "")
    if want_json:
        user_text += _JSON_SUFFIX
    system_part = "<|system|>" + _flint_text(system) if system else ""
    return system_part + "<|user|>" + user_text + "<|assistant|><think></think>"


_FILE_HEADER_MARKER = re.compile(
    r"^[ \t]*(?:#+[ \t]*)?===\s*FILE:\s*.+?===[ \t]*$", re.MULTILINE)


def strip_leaked_reasoning(text):
    """Drop reasoning a model wrote after its pre-closed think channel.

    Prompt text is escaped, so any ``</think>`` in the output was written by
    the model and everything before the last one is its thinking. Without it,
    slice from the first ``=== FILE: ... ===`` header line if one follows
    leading prose.
    """
    if not text:
        return text
    if "</think>" in text:
        return text.rsplit("</think>", 1)[1].lstrip()
    m = _FILE_HEADER_MARKER.search(text)
    if m and m.start() > 0:
        return text[m.start():]
    return text


def preclosed_prompt_for(model, system, prompt, want_json=False):
    """Return ``(prompt, stop)`` for a model with a verified pre-closed channel."""
    name = (model or "").lower()
    if "gemma-4" in name:
        return gemma4_preclosed_prompt(system, prompt, want_json), None
    if "flint" in name:
        return flint_preclosed_prompt(system, prompt, want_json), list(FLINT_STOP)
    raise ValueError("thinking=disabled currently supports Gemma 4 and Flint only")
