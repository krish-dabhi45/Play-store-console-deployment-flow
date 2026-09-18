"""Offline: turn a ledger entry into a proposed root fix (PRD §14). NOT on the
live deploy path — runs after a halted run. A human reads the proposal, makes the
change and writes the regression test by hand. Never auto-commits."""
from __future__ import annotations

from dataclasses import dataclass

from .errors import ErrorClass, LedgerEntry

_ROOT_FIXABLE = (ErrorClass.DATA_REJECTED, ErrorClass.NOVEL)


@dataclass
class RootFixProposal:
    target: str        # file+symbol to change, e.g. "deploy/spec.py:Listing.title"
    change: str         # the exact constraint to add
    rationale: str        # quoting Google's reason string


def propose_root_fix(entry: LedgerEntry) -> RootFixProposal:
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
    return RootFixProposal(target=target, change=change,
                           rationale=entry.google_reason or entry.raw_detail or "(no detail captured)")


def propose_for_run(entries: list[LedgerEntry]) -> list[RootFixProposal]:
    return [propose_root_fix(e) for e in entries if e.error_class in _ROOT_FIXABLE]
