"""t13: SEARCH/REPLACE patching of C# modules through the auto-patch build path."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llt import stages  # noqa: E402
from llt.lang_csharp import CSHARP_PROFILE  # noqa: E402
from llt.sandbox import Project  # noqa: E402

MODULE = "AppCode/ProtocolArgumentParser.cs"

SOURCE = """namespace XrmToolBox.AppCode
{
    public static class ProtocolArgumentParser
    {
        public static string[] SplitProtocolPayload(string payload)
        {
            return payload.Split(' ');
        }

        public static bool IsProtocolUrl(string value)
        {
            return value != null && value.StartsWith("xrmtoolbox://");
        }
    }
}
"""

GOOD = """<<<<<<< SEARCH
            return payload.Split(' ');
=======
            return payload.Split(new[] { ' ' }, System.StringSplitOptions.RemoveEmptyEntries);
>>>>>>> REPLACE
"""

BAD = """<<<<<<< SEARCH
            return payload.Split(' ');
=======
            if (payload == null) {
            return payload.Split(' ');
>>>>>>> REPLACE
"""


def _chunk():
    return SimpleNamespace(idx=1, name="c", spec="split payload", acceptance="splits",
                           module=MODULE)


def _project(tmp_path):
    target = tmp_path / MODULE
    target.parent.mkdir(parents=True)
    target.write_text(SOURCE, encoding="utf-8")
    return Project("demo", root=tmp_path, direct=True, allow_globs=(MODULE,),
                   auto_patch_min_bytes=200, profile=CSHARP_PROFILE), target


def _run(project, monkeypatch, reply):
    seen = {}

    def fake_call(spec, prompt, **kw):
        seen["prompt"] = prompt
        return stages.LLMResult(text=reply, role="codegen", model="m", seconds=0.1)

    monkeypatch.setattr(stages, "call", fake_call)
    res = stages.run_build(stages.StageSpec("build", "m", "codegen"), "goal", _chunk(), project)
    return res, seen


def test_symbol_spans_for_profile_dispatch():
    assert "ProtocolArgumentParser.SplitProtocolPayload" in stages._symbol_spans_for_profile(
        SOURCE, "csharp")
    assert stages._symbol_spans_for_profile("def f():\n    pass\n", "python") == {"f": [1, 2]}
    assert stages._symbol_spans_for_profile("x", "other") == {}


def test_search_replace_patches_split_protocol_payload(tmp_path, monkeypatch):
    project, target = _project(tmp_path)
    res, seen = _run(project, monkeypatch, GOOD)
    assert res.ok, res.detail
    out = target.read_text(encoding="utf-8")
    assert "RemoveEmptyEntries" in out
    assert "IsProtocolUrl" in out and "StartsWith" in out
    assert "SplitProtocolPayload" in seen["prompt"]


def test_unbalanced_brace_patch_is_rejected_without_touching_disk(tmp_path, monkeypatch):
    project, target = _project(tmp_path)
    res, _ = _run(project, monkeypatch, BAD)
    assert not res.ok
    assert target.read_text(encoding="utf-8") == SOURCE
