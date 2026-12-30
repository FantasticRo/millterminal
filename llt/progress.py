"""Read progress out of a validate result: how close a draft is, and why it fails.

Two questions the build loop could not answer until 2026-11-21:

* **Which draft was best?** project-d/t09 reached 19 of 20 tests in each
  of its three local attempts, then threw the draft away: attempt 1's final build
  did not even compile, so the chunk blocked on a SyntaxError and the next attempt
  started from an empty file at 15 of 20. `parse_pytest` scores a draft so the
  engine can keep the best one instead of the last one.

* **Is the loop still moving?** The same t09 attempts spent 15 of 19 builds
  re-failing ONE test (`checked-ignored-and-failed`). `parse_pytest().failing`
  is the identity the engine compares build to build to stop a chunk that is not
  converging.

`rules_for_failure` answers a third: *which contract rule does the failing test
check?* The six reviews of t09 quoted pytest's diff and never the sentence in R3
the model kept misreading (`row["output"]`, not `row["expected"]`).

Pure functions over strings: no engine, no store, no model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from .progress_multi import parse_dotnet_score_dict, parse_node_score_dict

#: `FAILED path::test_name[param-id]` -- pytest's short summary line. The `::`
#: is required so the loop's own "FAILED validation." banner never matches.
_FAILED = re.compile(r"^FAILED\s+(\S+::\S.*?)(?:\s+-\s.*)?\s*$", re.M)
_ERROR = re.compile(r"^ERROR\s+(\S+::\S.*?)(?:\s+-\s.*)?\s*$", re.M)
_COUNT = re.compile(r"(\d+)\s+(passed|failed|errors?)\b")
#: A contract rule line: "- R3: ...", "- R12 ...". Markdown list item, R-number.
_RULE_LINE = re.compile(r"^\s*-\s*\*{0,2}(R\d+)\b")


@dataclass(frozen=True)
class Score:
    """What one validate run proved about a draft."""

    passed: int = 0
    failed: int = 0
    errors: int = 0
    failing: tuple[str, ...] = field(default_factory=tuple)

    @property
    def collected(self) -> bool:
        """True when pytest actually ran tests, so `passed` means something.

        A draft that does not import scores nothing, however long it is: it is
        never "better" than any draft that ran.
        """
        return (self.passed + self.failed) > 0

    @property
    def total(self) -> int:
        return self.passed + self.failed + self.errors


def parse_pytest(detail: str) -> Score:
    """Score a validate result's text. Unknown or empty text scores zero.

    Counts come from the LAST summary line that has any (pytest prints one at
    the end; earlier lines can quote counts from a sub-run). Failing ids are
    the `FAILED`/`ERROR` node ids, sorted and de-duplicated so two runs that
    failed the same tests compare equal regardless of order.
    """
    text = detail or ""
    passed = failed = errors = 0
    for line in text.splitlines():
        found = _COUNT.findall(line)
        if not found:
            continue
        # A line like "1 failed, 19 passed in 0.22s" -- take the whole line.
        p = f = e = 0
        for num, kind in found:
            if kind == "passed":
                p = int(num)
            elif kind == "failed":
                f = int(num)
            else:
                e = int(num)
        passed, failed, errors = p, f, e
    ids = sorted(set(_FAILED.findall(text)) | set(_ERROR.findall(text)))
    return Score(passed=passed, failed=failed, errors=errors, failing=tuple(ids))


def parse_score(detail: str, profile_name: str = "python") -> Score:
    """Score validate output using the active language runner's format."""
    if profile_name == "csharp":
        parsed = parse_dotnet_score_dict(detail)
    elif profile_name == "web":
        parsed = parse_node_score_dict(detail)
        if parsed["passed"] + parsed["failed"] == 0:
            return parse_pytest(detail)
    else:
        return parse_pytest(detail)
    return Score(
        passed=parsed["passed"],
        failed=parsed["failed"],
        errors=parsed["errors"],
        failing=tuple(parsed["failing"]),
    )


def better(new: Score, old: Score | None) -> bool:
    """Whether `new` is a strictly better draft than `old`.

    More passing tests wins; a tie goes to the earlier draft (no churn). A run
    that collected nothing is never better.
    """
    if not new.collected:
        return False
    if old is None or not old.collected:
        return True
    return new.passed > old.passed


def _functions_under_test(failing: Iterable[str],
                         profile_name: str = "python") -> list[str]:
    """Candidate function names a failing test id points at."""
    names: list[str] = []
    for node in failing:
        test = node.split("::")[-1].split("[")[0]
        if profile_name in ("csharp", "web"):
            for part in re.split(r"[.](?=[A-Z_a-z])", test):
                part = part.split("(")[0]
                for prefix in ("test", "Test", "Should", "should"):
                    if part.startswith(prefix):
                        part = part[len(prefix):]
                        if part.startswith("_"):
                            part = part[1:]
                        break
                if part and part not in names:
                    names.append(part)
                for word in re.findall(r"[A-Za-z][A-Za-z0-9]*", part):
                    if word and word not in names:
                        names.append(word)
            # PascalCase/camelCase test methods commonly add a Test suffix.
            for part in list(names):
                if part.endswith("Test") and len(part) > 4:
                    bare = part[:-4]
                    if bare not in names:
                        names.append(bare)
        if test.startswith("test_"):
            test = test[len("test_"):]
        words = [w for w in test.split("_") if w]
        for n in range(len(words), 0, -1):
            cand = "_".join(words[:n])
            if cand not in names:
                names.append(cand)
    return names


def rules_for_failure(detail: str, references: Sequence[tuple[str, str]],
                      cap: int = 1500, profile_name: str = "python") -> str:
    """The contract rule lines behind the failing tests, verbatim, or "".

    Looks through the card's reference texts (the contract section the kanban
    adapter already attaches) for `- R<n>` rule lines that name a function the
    failing test exercises, as `name(` or `` `name` ``. Returns a block to put
    at the TOP of the next build's feedback, where truncation cannot reach it.
    """
    score = parse_score(detail, profile_name)
    if not score.failing or not references:
        return ""
    candidates = _functions_under_test(score.failing, profile_name)
    picked: list[str] = []
    for name in candidates:
        pat = re.compile(rf"(?<![\w.]){re.escape(name)}\(|`{re.escape(name)}`")
        for _label, body in references:
            for line in (body or "").splitlines():
                if _RULE_LINE.match(line) and pat.search(line):
                    rule = line.strip()
                    if rule not in picked:
                        picked.append(rule)
        if picked:
            # The longest name that matched anything is the function under
            # test; shorter prefixes would only drag in unrelated rules.
            break
    if not picked:
        return ""
    out = ("THE CONTRACT RULES THE FAILING TEST(S) CHECK -- re-read these word by "
           "word against your code; the test is right and the code is not:\n")
    for rule in picked:
        item = rule + "\n"
        if len(out) + len(item) > cap:
            break
        out += item
    return out.rstrip("\n")
