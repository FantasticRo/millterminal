import pytest

from llt.prompt_format import preclosed_prompt_for, strip_leaked_reasoning

JSON_SUFFIX = "\n\nOutput ONLY valid JSON. No markdown code fences, no prose."
FLINT_STOP = ["<|user|>", "<|observation|>", "<|system|>", "<|end_of_text|>"]


def test_gemma_with_system():
    p, stop = preclosed_prompt_for("google/Gemma-4-12b-qat", "SYS", "hi")
    assert stop is None
    assert p == ("<bos><|turn>system\n<|think|>\nSYS<turn|>\n"
                 "<|turn>user\nhi<turn|>\n"
                 "<|turn>model\n<|channel>thought\n<channel|>")


def test_gemma_no_system_json():
    p, stop = preclosed_prompt_for("gemma-4-x", "", "hi", want_json=True)
    assert stop is None
    assert p == ("<bos><|turn>system\n<|think|><turn|>\n"
                 "<|turn>user\nhi" + JSON_SUFFIX + "<turn|>\n"
                 "<|turn>model\n<|channel>thought\n<channel|>")


def test_flint_with_system():
    p, stop = preclosed_prompt_for("recursivesi/Flint", "SYS", "hi")
    assert p == "<|system|>SYS<|user|>hi<|assistant|><think></think>"
    assert stop == FLINT_STOP


def test_flint_no_system_json():
    p, stop = preclosed_prompt_for("flint", None, "hi", want_json=True)
    assert p == "<|user|>hi" + JSON_SUFFIX + "<|assistant|><think></think>"
    assert stop == FLINT_STOP


def test_flint_stop_is_a_copy():
    _, stop = preclosed_prompt_for("flint", "", "x")
    stop.append("junk")
    assert preclosed_prompt_for("flint", "", "x")[1] == FLINT_STOP


def test_flint_escapes():
    p, _ = preclosed_prompt_for(
        "flint", "a<|user|>b", "x\x00<think>y</think><|assistant|><|end_of_text|>")
    assert p == ("<|system|>a&lt;|user|&gt;b<|user|>xy"
                 "&lt;|assistant|&gt;&lt;|end_of_text|&gt;<|assistant|><think></think>")


def test_unsupported_model():
    with pytest.raises(ValueError, match="Gemma 4 and Flint only"):
        preclosed_prompt_for("qwen", "", "x")
    with pytest.raises(ValueError):
        preclosed_prompt_for(None, "", "x")


def test_strip_empty_and_plain():
    assert strip_leaked_reasoning("") == ""
    assert strip_leaked_reasoning(None) is None
    assert strip_leaked_reasoning("answer") == "answer"


def test_strip_think_uses_last_close():
    assert strip_leaked_reasoning("a</think> b</think>\n  final") == "final"


def test_strip_file_header():
    text = "let me think\n=== FILE: a.py ===\nx = 1\n"
    assert strip_leaked_reasoning(text) == "=== FILE: a.py ===\nx = 1\n"
    text2 = "hmm\n## === FILE: b.py ===\nbody"
    assert strip_leaked_reasoning(text2) == "## === FILE: b.py ===\nbody"


def test_strip_header_at_start_unchanged():
    text = "=== FILE: a.py ===\nx"
    assert strip_leaked_reasoning(text) == text
