"""Spec for llt.protocol_rules."""
import pytest

from llt.protocol_rules import final_status, validate_request

GOOD = {"protocol": 1, "goal": "fix add", "worktree": "/w", "allowed_files": ["calc.py"]}


def edit(**changes):
    return {**GOOD, **changes}


@pytest.mark.parametrize("request_obj, errors", [
    (GOOD, []),
    (edit(read_only_tests=[], verify=[], model=None), []),
    (edit(read_only_tests=["tests/test_calc.py"], verify=["python", "-m", "pytest"], model="m"), []),
    (edit(allowed_files=["a..b.py", "src/x.py"]), []),
    ([], ["request must be an object"]),
    (None, ["request must be an object"]),
    ({}, ["protocol must be 1", "goal must be a non-empty string", "worktree must be a non-empty string",
          "allowed_files must be a non-empty list of strings"]),
    (edit(protocol=2), ["protocol must be 1"]),
    (edit(protocol=True), ["protocol must be 1"]),
    (edit(protocol="1"), ["protocol must be 1"]),
    (edit(goal="  "), ["goal must be a non-empty string"]),
    (edit(worktree=5), ["worktree must be a non-empty string"]),
    (edit(allowed_files=[]), ["allowed_files must be a non-empty list of strings"]),
    (edit(allowed_files="calc.py"), ["allowed_files must be a non-empty list of strings"]),
    (edit(allowed_files=["a.py", ""]), ["allowed_files must be a non-empty list of strings"]),
    (edit(allowed_files=["/a.py", "\\b.py", "C:/c.py", "d/../e.py", "..\\f.py", "ok.py"]),
     ["allowed_files entry escapes the worktree: /a.py", "allowed_files entry escapes the worktree: \\b.py",
      "allowed_files entry escapes the worktree: C:/c.py", "allowed_files entry escapes the worktree: d/../e.py",
      "allowed_files entry escapes the worktree: ..\\f.py"]),
    (edit(read_only_tests=None), ["read_only_tests must be a list of strings"]),
    (edit(verify="pytest"), ["verify must be a list of strings"]),
    (edit(verify=["python", 3]), ["verify must be a list of strings"]),
    (edit(model=""), ["model must be a non-empty string"]),
    (edit(previous={}), []),
    (edit(previous={"summary": "s", "draft": {"files": {"a.py": "x"}, "passed": 1, "total": 2, "failing": ["t"]}}), []),
    (edit(previous="again"), ["previous must be an object"]),
    (edit(previous={"summary": 3}), ["previous.summary must be a string"]),
    (edit(previous={"draft": {"files": {"../a.py": "x"}}}), ["previous.draft is not valid"]),
    (edit(previous={"draft": {"files": {"a.py": 1}}}), ["previous.draft is not valid"]),
    (edit(previous={"draft": {"files": {}, "passed": "1"}}), ["previous.draft is not valid"]),
    (edit(zeta=1, alpha=2, model=7),
     ["model must be a non-empty string", "unknown field: alpha", "unknown field: zeta"]),
])
def test_validate_request(request_obj, errors):
    assert validate_request(request_obj) == errors


@pytest.mark.parametrize("args, status", [
    ((True, True, True, 1, 0), "cancelled"),
    ((False, True, True, 1, 0), "unavailable"),
    ((False, False, True, 1, 0), "infeasible"),
    ((False, False, False, 1, 0), "succeeded"),
    ((False, False, False, 2, 1), "failed"),
    ((False, False, False, 0, 0), "failed"),
    ((False, False, False, 0, 1), "failed"),
])
def test_final_status(args, status):
    assert final_status(*args) == status
