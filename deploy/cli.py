"""CLI entry points: run / manufacture / plan / preflight / deploy / status /
harden (PRD §15).

`run` is the orchestrator: the stages in order, first non-zero exit wins. Every
other subcommand is one stage on its own, and `run` calls those same functions —
it sequences them, it does not reimplement them.

Exit codes: 0 success/noop; 2 validation/data halt; 3 auth/not-found;
4 declined at gate; 1 unexpected. A failing stage's code becomes `run`'s code.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path

from pydantic import ValidationError as PydanticError

from .config import ConfigError, load_config
from .errors import ErrorClass, InputBlocked, PipelineHalt, classify
from .executor.apply import PreconditionError, deploy as run_deploy
from .executor.plan import make_plan
from .executor.state import get_state
from .gate import Halt
from .lock import DeployLocked, app_lock
from .harden import _ROOT_FIXABLE, propose_for_run
from .input_validator import advertising_id_use, load_input
from .listing_text import Finding
from .runstate import RunStateStore, make_run_id, spec_hash
from .spec import DeploymentSpec
from .validate import ValidationHalt, validate_spec


def _load_spec(path: str) -> DeploymentSpec:
    """Same contract as the manufacture front gate: a missing or malformed spec is
    a reported finding and exit 2, never a traceback."""
    p = Path(path)
    if not p.is_file():
        raise InputBlocked([Finding("spec", "missing", f"{path} does not exist")])
    try:
        return DeploymentSpec.model_validate_json(p.read_text())
    except PydanticError as e:
        raise InputBlocked([
            Finding(".".join(str(x) for x in err["loc"]) or "spec", "schema", err["msg"])
            for err in e.errors()]) from None


def _print_blocked(e: InputBlocked, label: str = "INPUT") -> int:
    for f in e.findings:
        print(f"{label} BLOCKED {f.field}: {f.message}", file=sys.stderr)
    return 2


def _print_halt(e: PipelineHalt) -> int:
    for r in e.reasons:
        print(f"{e.stage.upper()} HALT: {r}", file=sys.stderr)
    return 2


def _manufacture(cfg, inp, out: str | None) -> tuple[int, Path | None]:
    """The manufacture stage, returning (exit code, the spec file it wrote).

    cmd_manufacture is this plus printing the path; cmd_run is this plus handing
    the path to the next stage. That is what makes the sequence airtight: `run`
    deploys the file manufacture just produced, not whatever older file happens
    to sit at the same name."""
    from .manufacture import default_out, manufacture       # lazy: pulls in httpx

    try:
        spec = manufacture(cfg, inp)
    except PipelineHalt as e:
        return _print_halt(e), None
    p = Path(out) if out else default_out(spec)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(spec.model_dump_json(indent=2) + "\n")
    logging.getLogger(__name__).info("spec stored: %s", p)
    return 0, p


def cmd_manufacture(a: argparse.Namespace) -> int:
    cfg = load_config(a.env)
    try:
        inp = load_input(a.input, cfg)
    except InputBlocked as e:
        return _print_blocked(e)
    code, out = _manufacture(cfg, inp, a.out)
    if code == 0:
        print(out)
    return code


_SPEND = (("title", "20-30"), ("shortDescription", "60-80"),
          ("description", "700-4000"), ("whatsNew", "<=500, changelog only"))


def cmd_content(a: argparse.Namespace) -> int:
    """The content agent alone, for one locale: listing JSON + a spend table."""
    from .llm import NvidiaError
    from .manufacture import build_llm_client, content_node

    cfg = load_config(a.env)
    try:
        inp = load_input(a.input, cfg)
    except InputBlocked as e:
        return _print_blocked(e)
    locale = a.locale or inp.app.default_locale
    if locale not in inp.all_locales:
        print(f"INPUT BLOCKED locale: {locale!r} is not one of {inp.all_locales}", file=sys.stderr)
        return 2

    async def go():
        client = build_llm_client(cfg)
        try:
            return await content_node(client, cfg, inp, locale)
        finally:
            await client.aclose()
    try:
        out = asyncio.run(go())
    except PipelineHalt as e:
        return _print_halt(e)
    except NvidiaError as e:
        return _print_halt(PipelineHalt("manufacture", [f"LLM call failed: {e}"]))
    if "findings" in out:
        return _print_halt(PipelineHalt("manufacture", [f"{f.field}: {f.message}" for f in out["findings"]]))
    print(json.dumps(out["content"], indent=2, ensure_ascii=False))
    print(f"\n{'field':>16}  {'chars':>5}   target")
    for field, target in _SPEND:
        print(f"{field:>16}  {len(out['content'][field]):>5}   {target}")
    return 0


def cmd_plan(a: argparse.Namespace) -> int:
    cfg = load_config(a.env)
    try:
        spec = _load_spec(a.spec)
    except InputBlocked as e:
        return _print_blocked(e, "SPEC")
    try:
        validate_spec(cfg, spec)
    except ValidationHalt as e:
        for err in e.errors:
            print(f"error: {err.code}: {err.message}", file=sys.stderr)
        return 2

    from .executor import client
    from .executor.auth import make_client
    try:
        # make_client is INSIDE the try: a missing/unreadable key file raises
        # CredentialError here, which classifies as AUTH -> exit 3 below.
        svc = make_client(cfg.service_account_json)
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
    plan = make_plan(cfg, spec, observed,
                     RunStateStore(cfg.db_path).known_image_shas(spec.package_name))
    client.delete_edit(svc, spec.package_name, observed.edit_id)  # plan is read-only

    for note in plan.notes:
        print(f"note: {note}", file=sys.stderr)
    if not plan.edit_ops():
        print("no edit changes — remote details/listing/images/track/bundle already match the spec")
    for op in plan.ops:
        marker = " [IRREVERSIBLE]" if op.irreversible else ""
        print(f"{op.kind:16s} {op.key}{marker}")
    return 0


def cmd_preflight(a: argparse.Namespace) -> int:
    """The one command that proves Google ACCEPTS this spec.

    Everything else in this repo is checked against the pinned discovery document
    and a fake service: that proves the calls exist with valid field names, never
    that Google's servers accept them for a real app. This opens a real edit,
    applies every edit op, runs edits.validate — Google's own dry run — and then
    deletes the edit in a finally. It never commits and never posts Data Safety,
    so nothing reaches the store listing or a track."""
    from .executor import client
    from .executor.apply import execute_op
    from .executor.auth import make_client
    from .executor.plan import make_plan
    from .executor.state import get_state

    cfg = load_config(a.env)
    try:
        spec = _load_spec(a.spec)
    except InputBlocked as e:
        return _print_blocked(e, "SPEC")
    try:
        validate_spec(cfg, spec)
    except ValidationHalt as e:
        for err in e.errors:
            print(f"error: {err.code}: {err.message}", file=sys.stderr)
        return 2

    store = RunStateStore(cfg.db_path)
    try:
        with app_lock(cfg.db_path, spec.package_name):
            svc = make_client(cfg.service_account_json)
            observed = get_state(svc, spec)
            edit_id = observed.edit_id
            try:
                plan = make_plan(cfg, spec, observed,
                                 store.known_image_shas(spec.package_name))
                ops = plan.edit_ops()
                print(f"edit {edit_id}: applying {len(ops)} op(s), then Google's dry run")
                for op in ops:
                    print(f"  {op.kind:16s} {op.key}")
                    execute_op(svc, spec.package_name, edit_id, op)
                client.validate_edit(svc, spec.package_name, edit_id)
            finally:
                client.delete_edit(svc, spec.package_name, edit_id)
                print(f"edit {edit_id} deleted — nothing was published")
    except DeployLocked as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    except Exception as e:
        c = classify(e)
        if c.error_class == ErrorClass.NOT_FOUND:
            print("error: NOT_FOUND — run `python -m playconsole` first", file=sys.stderr)
            return 3
        if c.error_class == ErrorClass.AUTH:
            print(f"error: AUTH: {e}", file=sys.stderr)
            return 3
        if c.error_class == ErrorClass.DATA_REJECTED:
            print(f"error: DATA_REJECTED: {c.google_reason or e}", file=sys.stderr)
            if c.field:
                print(f"  field: {c.field}", file=sys.stderr)
            return 2
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("PREFLIGHT OK — Google accepted every request in this spec (dry run)")
    return 0


def cmd_deploy(a: argparse.Namespace) -> int:
    cfg = load_config(a.env)
    try:
        spec = _load_spec(a.spec)
    except InputBlocked as e:
        return _print_blocked(e, "SPEC")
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
    except DeployLocked as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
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


# --------------------------------------------------------------- the orchestrator


def _content_args(inp) -> list[str]:
    """The Play Console App-content flags for `python -m playconsole`, built from the
    input's human-owned answers (guide §5): privacy policy, ads, advertising ID
    (from the bundle's manifest unless the input says), category, contact,
    target audience, data safety, sign-in, financial/health/government, content
    rating. Only the captured "no/none" side of the four declarations is available,
    so a True there is left for the operator to set in the console (not guessed).
    Data safety goes through the deploy CSV when a csv_path is given; otherwise the
    "no data collected" declaration is sent only when the input records none."""
    ac = inp.app_content
    args: list[str] = []
    if inp.urls.privacy_policy_url:
        args += ["--privacy-policy", inp.urls.privacy_policy_url]
    if ac.contains_ads is not None:
        args += ["--ads", "yes" if ac.contains_ads else "no"]
    if advertising_id_use(inp) is False:
        args += ["--no-advertising-id"]
    if inp.app.category:
        args += ["--category", inp.app.category]
    if inp.contact.email:
        args += ["--contact-email", inp.contact.email]
        if inp.contact.phone:
            args += ["--contact-phone", inp.contact.phone]
        if inp.contact.website:
            args += ["--website", inp.contact.website]
    if ac.target_age_bands:
        args += ["--age-bands", *ac.target_age_bands]
    # Data safety: "No" (collects/shares no required user data), saved — by default,
    # like the other declarations. A csv_path carries the real answers instead, and an
    # explicit collects_user_data: true switches the "No" off (a csv_path is then needed).
    if (not inp.data_safety.csv_path and not ac.collects_user_data
            and not any(f.collected or f.shared for f in inp.data_safety.collected)):
        args += ["--no-data-collection"]
    if not ac.sign_in_required:
        args += ["--no-sign-in-required"]
    if not ac.has_financial_features:
        args += ["--no-financial-features"]
    if not ac.has_health_features:
        args += ["--no-health-features"]
    if not ac.is_government_app:
        args += ["--not-government"]
    if ac.rate_content_all_no and inp.contact.email:
        args += ["--content-rating", inp.contact.email]
    return args


def _create_shell(env: str, inp) -> tuple[int, str]:
    """The app-shell stage: `python -m playconsole`, run as a subprocess. Returns
    (exit code, numeric app id) — the id is captured from the tool's stdout so the
    rest of the flow can address the app's console-only content later.

    It is a separate program with its own exit-code contract (0 ready, 3 created
    but not fully set up, 4 refused by the local quota guard) that drives a
    signed-in Chrome, so it is RUN, not imported — importing it would mean
    faking sys.argv and catching its SystemExit, and would couple this runner to
    its internals. Name/package/language and every App-content answer come from the
    input, so the create ALSO fills App content in the same call (guide §5)."""
    argv = [sys.executable, "-m", "playconsole", "--env", env,
            "--package", inp.app.package_name, "--language", inp.app.default_locale]
    if inp.app.name:
        argv.insert(3, inp.app.name)        # positional, before the options
    argv += _content_args(inp)
    print(f"$ {' '.join(argv[1:])}", file=sys.stderr)
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    out = (proc.stdout or "").strip()
    if out:
        print(out)                          # forward the app id to our stdout, as before
    app_id = out.splitlines()[-1] if out else ""
    return proc.returncode, app_id


def _push_content(env: str, app_id: str, inp) -> int:
    """Push App content to an app that ALREADY exists, via `python -m playconsole
    --app-id`. Same console endpoints and answers as the create path; used when the
    app was created on an earlier run (its id comes from inp.app.app_id)."""
    args = _content_args(inp)
    if not args:
        return 0
    argv = [sys.executable, "-m", "playconsole", "--env", env, "--app-id", app_id, *args]
    print(f"$ {' '.join(argv[1:])}", file=sys.stderr)
    return subprocess.run(argv).returncode


def _app_exists(cfg, package_name: str) -> bool:
    """Can this service account open an edit on the package?

    That is exactly the capability plan and deploy need, and it is the only
    question Google answers: `edits.insert` returns 404 both for "no such app" and
    for "an app this account cannot see", which are the same thing from here. The
    edit is deleted immediately — nothing is published and no create quota is
    spent. Anything that is not a 404 (auth, network) is raised, never read as
    "missing": creating an app because the key was wrong would be unrecoverable."""
    from .executor import client
    from .executor.auth import make_client

    svc = make_client(cfg.service_account_json)
    try:
        edit_id = client.insert_edit(svc, package_name)["id"]
    except Exception as e:
        if classify(e).error_class == ErrorClass.NOT_FOUND:
            return False
        raise
    client.delete_edit(svc, package_name, edit_id)
    return True


def _ensure_app(cfg, env: str, inp) -> int:
    """Make the package deployable, creating the shell ONLY when Google says it is
    missing. Part of the ordinary sequence: an operator never has to notice that a
    first deploy needs an app and a second one does not.

    It runs AFTER manufacture deliberately. A create is irreversible and
    quota-limited (Google's per-account limit; 7-day lockout after a 429), so it is spent only once a
    listing exists to deploy — a manufacture that halts must not leave a permanent
    app shell behind. On an app that already exists this costs two API calls and
    changes nothing, so re-running is free."""
    pkg = inp.app.package_name
    try:
        exists = _app_exists(cfg, pkg)
    except Exception as e:
        classified = classify(e)
        if classified.error_class == ErrorClass.AUTH:
            print(f"error: AUTH: {e}", file=sys.stderr)
            return 3
        print(f"error: {e}", file=sys.stderr)
        return 1

    store = RunStateStore(cfg.db_path)
    if exists:
        print(f"app shell {pkg} already exists", file=sys.stderr)
        # App content (privacy policy, ads, ...) lives behind the console endpoints,
        # which address the app by its numeric console id — the androidpublisher API
        # never exposes it. The flow remembers the id of every app it creates, so an
        # existing app converges to the input on every run with no operator input;
        # app.app_id is only for an app created outside this flow.
        app_id = inp.app.app_id or store.app_id_for(pkg)
        if app_id:
            return _push_content(env, app_id, inp)
        if _content_args(inp):
            print(f"note: App content not pushed — {pkg} was not created by this flow, so its "
                  f"console id is unknown. Set app.app_id in the input to the id from its "
                  f"console URL (.../app/<id>/…) once; the flow then fills privacy policy, "
                  f"ads, category, data safety and the rest on it.", file=sys.stderr)
        return 0

    print(f"app shell {pkg} not found — creating it", file=sys.stderr)
    code, app_id = _create_shell(env, inp)    # create ALSO fills App content in one call
    if app_id:
        # Remembered BEFORE the exit-code check: exit 3 means the app EXISTS but its
        # content did not finish, and the next run must be able to reach it.
        store.remember_app_id(pkg, app_id)
    if code != 0:
        return code
    # A shell that now exists but the service account still cannot see is the one
    # outcome that reads as success and then fails at plan with the same 404 that
    # sent us here. Name it now, with the fix, instead of looping.
    try:
        if _app_exists(cfg, pkg):
            return 0
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"error: NOT_FOUND — {pkg} was created, but this service account still cannot see "
          f"it. Grant it access in Play Console -> Users and permissions (account-level, or "
          f"invite it to this app), then re-run.", file=sys.stderr)
    return 3


def _print_ledger(cfg, spec_path: Path | None) -> None:
    """Name the halt from the ledger, so `run` says WHY it stopped.

    Every terminal halt writes a ledger row, so for any deploy-stage failure this
    prints the recorded reason and the run id — the operator does not have to
    derive the run id by hand to go read it."""
    if spec_path is None or not Path(spec_path).is_file():
        return
    try:
        spec = DeploymentSpec.model_validate_json(Path(spec_path).read_text())
    except PydanticError:
        return
    run_id = make_run_id(spec.package_name, spec_hash(spec.model_dump_json()), spec.track.track)
    entries = RunStateStore(cfg.db_path).ledger_for_run(run_id)
    if not entries:
        return          # the stage halted before it ever started a run
    print("why it halted (from the ledger):", file=sys.stderr)
    for e in entries:
        where = f" [{e.op_key}]" if e.op_key else ""
        print(f"  {e.error_class.value}{where}: {e.google_reason}", file=sys.stderr)
    print(f"full record: python -m deploy status --run-id {run_id}", file=sys.stderr)


def cmd_run(a: argparse.Namespace) -> int:
    """manufacture -> app -> plan -> deploy, as one sequence.

    A thin runner and nothing more: it calls the very same stage functions the
    individual subcommands call, feeds each stage's output to the next, and stops
    at the first non-zero exit. No stage behaves differently under `run`, nothing
    is retried, and nothing is pushed through a failure — the operator's judgement
    about "did stage N succeed?" is the only thing being replaced, because that is
    the part that was living in their head.

    The `app` stage sits between manufacture and plan because plan and deploy both
    need a shell that exists: without it a first-ever deploy dies on Google's 404
    and the operator has to know to go and create one by hand."""
    cfg = load_config(a.env)
    # Loaded ONCE, up front: a malformed input must be caught before the app stage
    # spends an irreversible, quota-limited app create. full_run: the App-content
    # answers Google requires of every app (privacy policy) are checked here too,
    # before manufacture spends LLM time on a run that could never be released.
    try:
        inp = load_input(a.input, cfg, full_run=True)
    except InputBlocked as e:
        return _print_blocked(e)

    spec_path: Path | None = None
    from_spec = getattr(a, "from_spec", None)
    if from_spec:
        # An already-built spec (its LLM prose reviewed/edited in the dashboard):
        # manufacture is skipped, and app/plan/deploy run against this spec.
        spec_path = Path(from_spec)
        if not spec_path.is_file():
            print(f"error: --from-spec {from_spec} does not exist", file=sys.stderr)
            return 2

    def stage_app() -> int:
        return _ensure_app(cfg, a.env, inp)

    def stage_manufacture() -> int:
        nonlocal spec_path
        code, spec_path = _manufacture(cfg, inp, a.out)
        if code == 0:
            print(spec_path)
        return code

    def stage_plan() -> int:
        return cmd_plan(argparse.Namespace(env=a.env, spec=str(spec_path)))

    def stage_deploy() -> int:
        return cmd_deploy(argparse.Namespace(env=a.env, spec=str(spec_path), yes=a.yes))

    stages = [("app", stage_app), ("plan", stage_plan)]
    if not from_spec:
        stages.insert(0, ("manufacture", stage_manufacture))   # skipped when a spec is supplied
    if not a.plan_only:
        stages.append(("deploy", stage_deploy))

    total = len(stages)
    for i, (name, run_stage) in enumerate(stages, 1):
        print(f"\n=== [{i}/{total}] {name} ===", file=sys.stderr)
        code = run_stage()
        if code != 0:
            skipped = [n for n, _ in stages[i:]]
            print(f"\nHALTED at stage {i}/{total} ({name}), exit {code}.", file=sys.stderr)
            if skipped:
                print(f"did not run: {', '.join(skipped)}", file=sys.stderr)
            _print_ledger(cfg, spec_path)
            return code
    print(f"\n=== {total}/{total} stages OK ===", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="deploy", description="Google Play deployment pipeline.",
        epilog="one command for the whole pipeline:\n"
               "  python -m deploy run --input play_input.json\n"
               "everything else below is a single stage of it.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--env", default=".env", help="path to the .env file")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="THE ONE COMMAND: manufacture -> app -> plan -> deploy in order, "
                                   "stopping at the first stage that fails")
    r.add_argument("--input", required=True, help="path to play_input.json")
    r.add_argument("--out", help="where to write the manufactured spec "
                                 "(default: output/<package>-<version code>.json)")
    r.add_argument("--from-spec", dest="from_spec",
                   help="skip manufacture and use this already-built spec (e.g. one whose "
                        "LLM prose you edited in the dashboard); app/plan/deploy still run")
    r.add_argument("--plan-only", action="store_true",
                   help="stop after plan — manufacture and diff, never commit")
    r.add_argument("--yes", action="store_true", help="skip the approval gate (non-prod only)")
    r.set_defaults(func=cmd_run)

    m = sub.add_parser("manufacture",
                       help="input file -> LLM listing prose + derived fields -> a stored spec")
    m.add_argument("--input", required=True, help="path to play_input.json")
    m.add_argument("--out", help="default: output/<package>-<first version code>.json in the repo")
    m.set_defaults(func=cmd_manufacture)

    c = sub.add_parser("content", help="run the content agent alone for one locale, print listing + spend")
    c.add_argument("--input", required=True, help="path to play_input.json")
    c.add_argument("--locale", help="default: app.default_locale")
    c.set_defaults(func=cmd_content)

    pl = sub.add_parser("plan", help="print the plan diff, no store call")
    pl.add_argument("--spec", required=True)
    pl.set_defaults(func=cmd_plan)

    pf = sub.add_parser("preflight",
                        help="apply the spec to a REAL edit + Google's dry run, then delete it "
                             "(never commits, never posts Data Safety)")
    pf.add_argument("--spec", required=True)
    pf.set_defaults(func=cmd_preflight)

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
    logging.basicConfig(level="INFO", format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as e:
        for var, msg in e.problems:
            print(f"CONFIG BLOCKED {var}: {msg}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
