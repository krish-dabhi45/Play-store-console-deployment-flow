"""Offline: turn a ledger entry into a proposed root fix + regression test
(PRD §14). NOT on the live deploy path — runs after a halted run. An LLM MAY
draft this; a human MUST approve before merge. Never auto-commits."""
from __future__ import annotations

from dataclasses import dataclass

from .errors import ErrorClass, LedgerEntry

_ROOT_FIXABLE = (ErrorClass.DATA_REJECTED, ErrorClass.NOVEL)


@dataclass
class RootFixProposal:
    target: str        # file+symbol to change, e.g. "deploy/spec.py:Listing.title"
    change: str         # the exact constraint to add
    test: str            # a pytest regression test as source text
    rationale: str        # quoting Google's reason string


_TEST_TEMPLATE = '''def test_regression_{n}():
    """Regression for ledger entry #{entry_id}: {reason}"""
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


def propose_root_fix(entry: LedgerEntry, spec_json: str = "{}") -> RootFixProposal:
    if entry.error_class not in _ROOT_FIXABLE:
        raise ValueError(
            f"propose_root_fix: ledger entry #{entry.id} is {entry.error_class.value}, "
            "not root-fixable (only DATA_REJECTED/NOVEL are)")
    target = f"deploy/spec.py:{entry.field}" if entry.field else "deploy/validate.py:<new rule>"
    change = (
        f"Add/tighten a Pydantic constraint on {entry.field!r} so this input is rejected "
        "locally before it ever reaches the store."
        if entry.field else
        "Add a validate.py rule matching this error's condition, keyed by a stable code.")
    test_src = _TEST_TEMPLATE.format(n=entry.id or "X", entry_id=entry.id,
                                     reason=(entry.google_reason or "").replace("\n", " "),
                                     spec_json=spec_json)
    return RootFixProposal(target=target, change=change, test=test_src,
                           rationale=entry.google_reason or entry.raw_detail or "(no detail captured)")


def propose_for_run(entries: list[LedgerEntry], spec_json: str = "{}") -> list[RootFixProposal]:
    return [propose_root_fix(e, spec_json) for e in entries if e.error_class in _ROOT_FIXABLE]
