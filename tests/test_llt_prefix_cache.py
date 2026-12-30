"""The static prefix of each build prompt must be byte-identical across attempts,
so the model server's KV cache is reused and only the tail is recomputed."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from llt import prompts  # noqa: E402

RULES = "1. No network.\n2. No stubs.\n" * 20
FACTS = "VERIFIED CONSTANTS AND FACTS\n- USDC = 6 decimals\n"
BIG_FILE = "def f(x):\n    return x + 1\n" * 640  # ~16 KB


def _common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _kw(attempt: int, body_key: str):
    return {
        "rules": RULES,
        "facts": FACTS,
        body_key: BIG_FILE,
        "goal": f"goal {attempt}",
        "name": "chunk",
        "spec": f"spec for attempt {attempt}: " + "detail " * attempt,
        "acceptance": "it works",
        "module": "pkg/mod.py",
        "research": f"research notes {attempt}" * attempt,
        "feedback": "" if attempt == 1 else f"\nFAILED attempt {attempt - 1}: boom\n",
    }


CASES = [
    ("BUILD_PROMPT_INREPO", "existing", {}),
    ("SPLICE_PROMPT", "context", {"qualnames": "f"}),
    ("PATCH_PROMPT", "context", {"symbols": "f, g"}),
]


@pytest.mark.parametrize("name,body_key,extra", CASES)
def test_prefix_is_stable_across_attempts(name, body_key, extra):
    tpl = getattr(prompts, name)
    out = [tpl.format(**_kw(a, body_key), **extra) for a in (1, 2, 3)]
    static_end = max(o.index(BIG_FILE) + len(BIG_FILE) for o in out)
    for o in out[1:]:
        common = _common_prefix(out[0], o)
        assert common >= out[0].index(BIG_FILE) + len(BIG_FILE)
        assert common / min(len(out[0]), len(o)) > 0.8
    assert out[0].index(RULES) < out[0].index("goal ")
    assert out[0].index(FACTS) < out[0].index("goal ")
    assert static_end > 0


def test_build_prompt_variants_keep_static_blocks_first():
    kw = _kw(2, "existing")
    kw.update(test_path="tests/test_x.py", file_count=2, file_list="a.py, b.py",
              file_blocks="=== FILE: a.py ===\n=== FILE: b.py ===")
    for name in ("BUILD_PROMPT", "BUILD_PROMPT_INREPO_MULTI"):
        out = getattr(prompts, name).format(**kw)
        assert out.index(RULES) < out.index(BIG_FILE) < out.index("goal 2")
        assert out.index("FAILED attempt 1") > out.index("goal 2")


def test_patch_prompt_names_only_patch_blocks():
    for text in (prompts.PATCH_PROMPT, prompts.PATCH_SYSTEM):
        for marker in ("ADD_IMPORT", "REPLACE", "ADD_AFTER", "=== END ==="):
            assert marker in text
