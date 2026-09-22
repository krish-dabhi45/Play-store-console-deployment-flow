"""Human approval gates (PRD §11 step 3, §18).

Two gates, both injectable (`confirm` defaults to builtin `input`, so tests and
--yes pass a lambda) and both governed by `require_approval`:

  gate()        BEFORE the edit is built — refuses to stage irreversible ops
                (production / staged rollout) that were not asked for.
  review_gate() AFTER everything is staged and Google's dry run passed, BEFORE the
                commit that publishes — a human sees exactly what will go live.

All prompts and their content print to STDERR: stdout is the deploy result JSON.
"""
from __future__ import annotations

import sys

from .executor.plan import Plan
from .spec import DeploymentSpec


class Halt(Exception):
    pass


def gate(plan: Plan, require_approval: bool, confirm=input) -> None:
    """Raise Halt("declined") if an irreversible op isn't approved."""
    irreversible = plan.irreversible_ops()
    if not irreversible or not require_approval:
        return
    print("The following ops are IRREVERSIBLE (production / rollout < 100%):", file=sys.stderr)
    for op in irreversible:
        print(f"  - {op.kind} ({op.key})", file=sys.stderr)
    answer = confirm("Proceed? [y/N] ").strip().lower()
    if answer not in ("y", "yes"):
        raise Halt("declined")


def review_gate(plan: Plan, spec: DeploymentSpec, require_approval: bool, confirm=input) -> None:
    """Manual review after staging, before publish. Raise Halt("declined at review")
    if not approved — the caller then abandons the edit, so nothing is published.

    A staged edit is invisible in the Play Console UI, so this prints what will go
    live: the exact listing text per locale, the ops that will commit, and the fact
    that Google's dry run already accepted them. Skipped when require_approval is
    off or the plan stages nothing (a re-run where remote already matches)."""
    ops = plan.edit_ops()
    if not require_approval or not ops:
        return
    r = spec.track.release
    print("\nREADY TO PUBLISH — Google's dry run passed. Committing writes these changes "
          "to your Play Console app:", file=sys.stderr)
    print(f"  package : {spec.package_name}", file=sys.stderr)
    if plan.has("set_track"):
        named = f" \"{r.name}\"" if r.name else ""
        print(f"  release :{named} on {spec.track.track} ({r.status})  version code(s) "
              f"{r.version_codes}", file=sys.stderr)
        for locale, text in r.release_notes.items():
            print(f"    notes [{locale}]: {text[:100]}", file=sys.stderr)
    else:
        print("  release : none — store listing & details only (no bundle uploaded, "
              "nothing goes to a track)", file=sys.stderr)
    for locale, listing in spec.listings.items():
        print(f"  [{locale}] title: {listing.title}", file=sys.stderr)
        print(f"        short: {listing.short_description}", file=sys.stderr)
    print("  staged: " + ", ".join(op.key for op in ops), file=sys.stderr)
    answer = confirm("Publish now? [y/N] ").strip().lower()
    if answer not in ("y", "yes"):
        raise Halt("declined at review")
