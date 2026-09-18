"""CLI entry points: manufacture / plan / deploy / status / harden (PRD §15).

Exit codes: 0 success/noop; 2 validation/data halt; 3 auth/not-found;
4 declined at gate; 1 unexpected.
"""
from __future__ import annotations

import argparse
import json
import sys

from .config import load_config
from .errors import ErrorClass, classify
from .executor.apply import PreconditionError, deploy as run_deploy
from .executor.plan import make_plan
from .executor.state import get_state
from .gate import Halt
from .harden import _ROOT_FIXABLE, propose_for_run
from .runstate import RunStateStore
from .spec import DeploymentSpec, PlayInput
from .validate import ValidationHalt, validate_spec


def _load_spec(path: str) -> DeploymentSpec:
    with open(path) as f:
        return DeploymentSpec.model_validate_json(f.read())


def cmd_manufacture(a: argparse.Namespace) -> int:
    from .llm import NvidiaError                            # lazy: pulls in httpx
    from .manufacture import ManufactureError, manufacture

    cfg = load_config(a.env)
    with open(a.input) as f:
        inp = PlayInput.model_validate_json(f.read())
    try:
        spec = manufacture(cfg, inp)
    except ValidationHalt as e:
        for err in e.errors:
            print(f"error: {err.code}: {err.message}", file=sys.stderr)
        return 2
    except ManufactureError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except NvidiaError as e:
        # bad key, wrong model id, rate limit outlasting the retries, truncation:
        # nothing was written, so this halts like any other data problem.
        print(f"error: LLM: {e}", file=sys.stderr)
        return 2
    with open(a.out, "w") as f:
        f.write(spec.model_dump_json(indent=2))
    print(a.out)
    return 0


def cmd_plan(a: argparse.Namespace) -> int:
    cfg = load_config(a.env)
    spec = _load_spec(a.spec)
    try:
        validate_spec(cfg, spec)
    except ValidationHalt as e:
        for err in e.errors:
            print(f"error: {err.code}: {err.message}", file=sys.stderr)
        return 2

    from .executor import client
    from .executor.auth import make_client
    svc = make_client(cfg.service_account_json)
    try:
        observed = get_state(svc, spec)
    except Exception as e:
        classified = classify(e)
        if classified.error_class == ErrorClass.NOT_FOUND:
            print("error: NOT_FOUND — run `python -m playconsole` first", file=sys.stderr)
            return 3
        if classified.error_class == ErrorClass.AUTH:
            print(f"error: AUTH: {e}", file=sys.stderr)
            return 3
        print(f"error: {e}", file=sys.stderr)
        return 1
    plan = make_plan(cfg, spec, observed)
    client.delete_edit(svc, spec.package_name, observed.edit_id)  # plan is read-only

    if not plan.edit_ops():
        print("no edit changes — remote details/listing/images/track/bundle already match the spec")
    for op in plan.ops:
        marker = " [IRREVERSIBLE]" if op.irreversible else ""
        print(f"{op.kind:16s} {op.key}{marker}")
    return 0


def cmd_deploy(a: argparse.Namespace) -> int:
    cfg = load_config(a.env)
    spec = _load_spec(a.spec)
    store = RunStateStore(cfg.db_path)
    prod = spec.track.track == "production"
    if a.yes and prod:
        print("note: --yes is ignored on production; approve interactively", file=sys.stderr)
    confirm = (lambda _: "y") if a.yes and not prod else input
    try:
        result = run_deploy(cfg, spec, store=store, confirm=confirm)
    except ValidationHalt as e:
        for err in e.errors:
            print(f"error: {err.code}: {err.message}", file=sys.stderr)
        return 2
    except PreconditionError as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    except Halt as e:
        print(f"declined: {e}", file=sys.stderr)
        return 4
    except Exception as e:
        classified = classify(e)
        if classified.error_class in (ErrorClass.AUTH, ErrorClass.NOT_FOUND):
            print(f"error: {classified.error_class.value}: {e}", file=sys.stderr)
            return 3
        if classified.error_class == ErrorClass.DATA_REJECTED:
            print(f"error: DATA_REJECTED: {classified.google_reason or e}", file=sys.stderr)
            return 2
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    cfg = load_config(a.env)
    store = RunStateStore(cfg.db_path)
    print(json.dumps(store.status(a.run_id), indent=2, default=str))
    return 0


def cmd_harden(a: argparse.Namespace) -> int:
    cfg = load_config(a.env)
    store = RunStateStore(cfg.db_path)
    entries = store.ledger_for_run(a.run_id)
    fixable = [e for e in entries if e.error_class in _ROOT_FIXABLE]
    if not fixable:
        print("no root-fixable ledger entries for this run")
        return 0
    # Print the proposal and the ledger entry behind it; the regression test is
    # written by hand, against the spec JSON below.
    for entry, prop in zip(fixable, propose_for_run(fixable)):
        print(f"--- target: {prop.target} ---")
        print(f"change: {prop.change}")
        print(f"rationale: {prop.rationale}")
        print(f"ledger entry #{entry.id} ({entry.error_class.value}) at {entry.ts}")
        print(f"  http_status: {entry.http_status}")
        print(f"  field:       {entry.field}")
        print(f"  op_key:      {entry.op_key}")
        print(f"  raw_detail:  {entry.raw_detail}")
    print(f"\nspec deployed by this run:\n{store.get_spec_json(a.run_id) or '{}'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="deploy", description="Google Play deployment pipeline.")
    p.add_argument("--env", default=".env", help="path to the .env file")
    sub = p.add_subparsers(dest="command", required=True)

    m = sub.add_parser("manufacture", help="input file -> LLM listing prose + derived fields -> spec.json")
    m.add_argument("--input", required=True, help="path to play_input.json")
    m.add_argument("--out", default="spec.json")
    m.set_defaults(func=cmd_manufacture)

    pl = sub.add_parser("plan", help="print the plan diff, no store call")
    pl.add_argument("--spec", required=True)
    pl.set_defaults(func=cmd_plan)

    d = sub.add_parser("deploy", help="dry-run + commit a spec")
    d.add_argument("--spec", required=True)
    d.add_argument("--yes", action="store_true", help="skip the approval gate (non-prod only)")
    d.set_defaults(func=cmd_deploy)

    s = sub.add_parser("status", help="run + phase + ledger state")
    s.add_argument("--run-id", required=True)
    s.set_defaults(func=cmd_status)

    h = sub.add_parser("harden", help="print RootFixProposal(s) for a run's ledger")
    h.add_argument("--run-id", required=True)
    h.set_defaults(func=cmd_harden)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
