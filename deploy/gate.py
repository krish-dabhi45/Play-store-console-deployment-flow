"""Human approval on irreversible ops (PRD §11 step 3, §18)."""
from __future__ import annotations

from .executor.plan import Plan


class Halt(Exception):
    pass


def gate(plan: Plan, require_approval: bool, confirm=input) -> None:
    """Raise Halt("declined") if an irreversible op isn't approved.

    `confirm` is injectable (defaults to builtin input) so this can run
    non-interactively in tests / --yes mode by passing a lambda.
    """
    irreversible = plan.irreversible_ops()
    if not irreversible or not require_approval:
        return
    print("The following ops are IRREVERSIBLE (production / rollout < 100%):")
    for op in irreversible:
        print(f"  - {op.kind} ({op.key})")
    answer = confirm("Proceed? [y/N] ").strip().lower()
    if answer not in ("y", "yes"):
        raise Halt("declined")
