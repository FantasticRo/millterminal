"""Workspace preflight sweep and plan-constant sanitizer for LocalMill."""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from .config import Contract
from .gates_python import _EVM_ADDRESS, _fabricated_address, _structural_checks
from .prompts import PLAN_ADDRESS_REDACTION
from .sandbox import Project

_DEFAULT_CONTRACT = Contract()


@dataclass(frozen=True)
class Preflight:
    """What a run inherited from whatever ran in this workspace before it."""

    swept: tuple[str, ...] = ()
    findings: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return not self.swept and not self.kept

    def summary(self) -> str:
        if self.clean:
            return "workspace clean"
        bits = []
        if self.swept:
            bits.append(f"quarantined {len(self.swept)} inherited file(s): "
                        + ", ".join(self.swept))
        if self.kept:
            bits.append("LEFT IN PLACE because a sealed chunk owns them (the contract "
                        "changed under sealed work -- re-run in a fresh project): "
                        + ", ".join(self.kept))
        return "; ".join(bits)


def all_findings(project: Project, contract: Contract) -> list:
    """Every structural finding in the project, from every check."""
    out: list = []
    for _headline, runner in _structural_checks(project, contract):
        out.extend(runner())
    return out


def run_preflight(
    project: Project, contract: Contract | None = None,
    protect: Collection[str] = (),
) -> Preflight:
    """Sweep debris out of the workspace before the loop starts. No model."""
    contract = contract or _DEFAULT_CONTRACT
    findings = all_findings(project, contract)
    if not findings:
        return Preflight()

    guarded = {str(p).replace("\\", "/").lstrip("./") for p in protect}
    offending = list(dict.fromkeys(
        f.rel for f in findings if getattr(f, "rel", None)
    ))
    kept = [r for r in offending if r in guarded]
    doomed = [r for r in offending if r not in guarded]

    targets: list[str] = []
    for rel in doomed:
        for companion in project.related(rel):
            if companion not in targets and companion not in guarded:
                targets.append(companion)

    swept = project.quarantine(targets)
    return Preflight(
        swept=tuple(swept),
        findings=tuple(str(f) for f in findings if getattr(f, "rel", "") not in guarded),
        kept=tuple(kept),
    )


def sanitize_plan(
    specs: list[dict], contract: Contract | None = None,
) -> tuple[list[dict], list[str]]:
    """Strip chain constants out of a PLAN that the gate would refuse in code."""
    contract = contract or _DEFAULT_CONTRACT
    removed: list[str] = []
    cleaned: list[dict] = []
    for i, spec in enumerate(specs, start=1):
        out = dict(spec)
        for field_name in ("spec", "acceptance", "name", "module"):
            text = str(out.get(field_name) or "")
            if not text:
                continue
            new = text
            for addr in dict.fromkeys(_EVM_ADDRESS.findall(text)):
                if addr.lower() in contract.known_addresses:
                    continue
                reason = _fabricated_address(addr)
                if reason is None and contract.require_known_addresses:
                    reason = "is not in the contract's verified constants"
                if reason is None:
                    continue
                new = new.replace(addr, PLAN_ADDRESS_REDACTION)
                removed.append(
                    f"chunk {i} ({out.get('name') or '?'}) {field_name}: {addr} "
                    f"removed -- it {reason}"
                )
            out[field_name] = new
        cleaned.append(out)
    return cleaned, removed
