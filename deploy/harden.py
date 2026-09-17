"""Offline: turn a ledger entry into a proposed root fix + regression test
(PRD §14). NOT on the live deploy path — runs after a halted run. It PROPOSES;
a human approves and merges. Never auto-commits."""
from __future__ import annotations

import json
from dataclasses import dataclass

from .errors import ErrorClass, LedgerEntry

# Google's API field name (last path segment) -> our spec symbol.
_FIELD_MAP = {
    "title": ("Listing", "title"),
    "shortDescription": ("Listing", "short_description"),
    "fullDescription": ("Listing", "full_description"),
    "versionCodes": ("Release", "version_codes"),
    "userFraction": ("Release", "user_fraction"),
    "releaseNotes": ("Release", "release_notes"),
    "safetyLabels": ("DataSafety", "safety_labels_csv"),
}


@dataclass
class RootFixProposal:
    ledger_id: int | None
    target: str      # file + symbol to change
    change: str      # the exact constraint to add
    test: str        # pytest source that FAILS while the bad input is still accepted
    rationale: str   # Google's reason string, verbatim


def _symbol(google_field: str | None) -> tuple[str, str] | None:
    if not google_field:
        return None
    return _FIELD_MAP.get(google_field.replace("[", ".").split(".")[-1].rstrip("]"))


def _change(sym: tuple[str, str] | None, spec: dict | None) -> str:
    if sym and sym[0] == "Listing" and spec:
        rejected = max(len(l[sym[1]]) for l in spec["listings"].values())
        return (f"Listing.{sym[1]}: set max_length to at most {rejected - 1} "
                f"(Google rejected a {rejected}-char value).")
    if sym:
        return f"{sym[0]}.{sym[1]}: add a constraint that rejects the value in this run's spec."
    return "Add a validate.py rule matching Google's reason, with a stable error code."


def _test(entry: LedgerEntry, spec_json: str | None) -> str:
    if not spec_json:
        return "# no spec stored for this run — paste the rejected spec to build a test"
    reason = (entry.google_reason or "").replace('"""', "'")
    return f'''def test_regression_ledger_{entry.id}():
    """Ledger #{entry.id}: {reason}"""
    import json
    import pytest
    from deploy.config import DeployConfig
    from deploy.spec import DeploymentSpec
    from deploy.validate import validate_spec

    raw = json.loads({spec_json!r})
    raw["aab_path"], raw["images"] = None, {{}}  # isolate the rule: no local-file checks
    with pytest.raises(Exception):
        validate_spec(DeployConfig(), DeploymentSpec.model_validate(raw))
'''


def propose_root_fix(entry: LedgerEntry, spec_json: str | None = None) -> RootFixProposal:
    if entry.error_class not in (ErrorClass.DATA_REJECTED, ErrorClass.NOVEL):
        raise ValueError(f"ledger #{entry.id} is {entry.error_class.value}, not root-fixable")
    sym = _symbol(entry.field)
    spec = json.loads(spec_json) if spec_json else None
    return RootFixProposal(
        ledger_id=entry.id,
        target=f"deploy/spec.py:{sym[0]}.{sym[1]}" if sym else "deploy/validate.py:<new rule>",
        change=_change(sym, spec),
        test=_test(entry, spec_json),
        rationale=entry.google_reason or entry.raw_detail or "(no detail captured)",
    )


def propose_for_run(entries: list[LedgerEntry], spec_json: str | None = None) -> list[RootFixProposal]:
    return [propose_root_fix(e, spec_json) for e in entries
            if e.error_class in (ErrorClass.DATA_REJECTED, ErrorClass.NOVEL)]
