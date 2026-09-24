"""Execute a Plan: Data Safety -> edit ops -> dry-run validate -> commit
(PRD §11, §11A). The step SEQUENCE never changes; only which ops are emitted
varies (decided by plan.py's diff)."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from ..config import DeployConfig
from ..errors import CredentialError, ErrorClass, LedgerEntry, classify
from ..gate import Halt, gate, review_gate
from ..lock import app_lock
from ..retry import with_retry
from ..runstate import RunStateStore, make_run_id, spec_hash
from ..spec import DeploymentSpec
from ..validate import ValidationHalt, validate_spec
from . import client
from .auth import make_client
from .plan import NON_EDIT_PHASES, Op, _sha256, make_plan, unsatisfiable_version_codes
from .state import get_state

log = logging.getLogger(__name__)

_HALT_MESSAGES = {
    ErrorClass.AUTH: "AUTH: check the service account's Play Console permissions/scope.",
    ErrorClass.NOT_FOUND: (
        "NOT_FOUND: the app shell does not exist yet (or has no first bundle). Run "
        "`python -m playconsole` to create it first (PRD §22)."),
}


# The Play Console app permission each step needs (Play Console Help, "Add developer
# account users and manage permissions", answer/9844686). Opening an edit needs only
# "View app information", which an ACCOUNT-level grant extends to apps added later;
# these are APP-level, and a grant made for chosen apps does not reach a new one.
_PERMISSION_FOR = {
    "set_listing": "Manage store presence",
    "set_details": "Manage store presence",
    "set_images": "Manage store presence",
    "set_data_safety": "Manage policy declarations",
}
_RELEASE_PERMISSION = {True: "Release to production, exclude devices, and use Play App Signing",
                       False: "Release apps to testing tracks"}


def _service_account_email(service_account_json: str) -> str:
    try:
        return json.loads(Path(service_account_json).read_text())["client_email"]
    except (OSError, ValueError, KeyError, TypeError):
        return f"the service account in {service_account_json}"


def _auth_hint(cfg: DeployConfig, spec: DeploymentSpec, kinds: list[str]) -> str:
    """The AUTH halt, said about THIS account, app and run: who was refused, and the
    permission each staged step needs. Google's 403 names none of them."""
    perms: list[str] = []
    for kind in kinds:
        perm = (_RELEASE_PERMISSION[spec.track.track == "production"]
                if kind in ("set_track", "upload_bundle") else _PERMISSION_FOR.get(kind))
        if perm and perm not in perms:
            perms.append(perm)
    need = ", ".join(f'"{x}"' for x in perms) or '"View app information (read-only)"'
    return (f"AUTH: Google refused {_service_account_email(cfg.service_account_json)} on "
            f"{spec.package_name}. In the Play Console account that owns {spec.package_name}: "
            f"Users and permissions -> that account -> App permissions must give "
            f"{spec.package_name} {need}. Permissions granted for chosen apps do not cover an "
            f"app created after them: add {spec.package_name} there, or grant them for all apps.")


class PreconditionError(RuntimeError):
    """P0: the app shell is missing — instruct the user to run playconsole create."""


def execute_op(svc, package_name: str, edit_id: str, op: Op,
               store: RunStateStore | None = None) -> None:
    if op.kind == "upload_bundle":
        client.upload_bundle(svc, package_name, edit_id, op.payload["aab_path"])
    elif op.kind == "set_details":
        client.set_details(svc, package_name, edit_id, op.payload["details"])
    elif op.kind == "set_listing":
        client.set_listing(svc, package_name, edit_id, op.payload["listing"])
    elif op.kind == "set_images":
        p = op.payload
        stored = client.replace_images(svc, package_name, edit_id, p["locale"],
                                       p["image_type"], p["paths"])
        if store is not None:
            for path, image in zip(p["paths"], stored):
                remote = (image or {}).get("sha256")
                if remote:
                    store.record_image_sha(package_name, _sha256(path), remote)
    elif op.kind == "set_track":
        client.set_track(svc, package_name, edit_id, op.payload["track"], op.payload["release"])
    else:
        raise ValueError(f"execute_op: unknown edit op kind {op.kind!r}")


def _abandon(svc, store: RunStateStore, run_id: str, package_name: str, edit_id: str) -> None:
    """Delete the edit so nothing is half-published. Never masks the caller's error.

    Every op staged in this edit dies with it, so their phase markers go too: a
    retry on a FRESH edit must re-apply them, or it commits an edit missing the
    work and still reports success. Phases in NON_EDIT_PHASES (Data Safety is its
    own POST, outside the edit) really did happen, so they survive.

    This is the difference between abandoning and crash-resume: a resumed edit
    still holds its staged ops, so there the markers must NOT be cleared."""
    try:
        client.delete_edit(svc, package_name, edit_id)
    except Exception as e:
        log.warning("could not delete edit %s (it will expire on its own): %s", edit_id, e)
    store.set_edit(run_id, None)
    dropped = store.clear_phases_except(run_id, NON_EDIT_PHASES)
    if dropped:
        log.info("edit %s abandoned: %d staged op(s) must be re-applied on a fresh edit",
                 edit_id, dropped)


def record_halt(store: RunStateStore, run_id: str, error_class: ErrorClass,
                op_key: str | None, reason: str, field: str | None = None,
                http_status: int | None = None, raw_detail: str | None = None) -> int:
    """Write ONE ledger row for a terminal halt and return its id.

    Every halt goes through here, root-fixable or not. `status --run-id` reads
    the ledger, so a class that is only logged leaves a run that says "halted"
    and cannot say why once the operator's scrollback is gone — the reason has
    to outlive the process. harden.py still proposes fixes for DATA_REJECTED and
    NOVEL alone; the other rows are there to be read, not acted on.

    The row is written BEFORE the status flips to halted: a crash in between
    then leaves a run still marked running with its reason recorded, which is
    recoverable, rather than a halted run with an empty ledger, which is not."""
    entry_id = store.add_ledger_entry(LedgerEntry(
        run_id=run_id, error_class=error_class, http_status=http_status, field=field,
        google_reason=reason, raw_detail=raw_detail, op_key=op_key))
    log.error("halt: run=%s op=%s ledger=%s class=%s reason=%s",
              run_id, op_key, entry_id, error_class.value, reason)
    return entry_id


def handle_error(store: RunStateStore, run_id: str, op_key: str | None, exc: Exception,
                 auth_hint: str | None = None) -> None:
    """Classify a store-side failure, ledger it, mark the run halted."""
    classified = classify(exc)
    # google_reason is only populated from a structured HttpError body; for a
    # RefreshError or a CredentialError the exception text IS the reason, and it
    # is more specific than the generic operator hint below.
    record_halt(store, run_id, classified.error_class, op_key,
                classified.google_reason or classified.message,
                field=classified.field, http_status=classified.http_status,
                raw_detail=classified.raw_detail)
    # CredentialError already states its own fix (the file/env var); the generic
    # AUTH hint would send the operator to Play Console permissions instead.
    hint = None if isinstance(exc, CredentialError) else (
        auth_hint if auth_hint and classified.error_class == ErrorClass.AUTH
        else _HALT_MESSAGES.get(classified.error_class))
    if hint:
        log.error("halt: run=%s %s", run_id, hint)
    store.mark_status(run_id, "halted")


def _read(cfg: DeployConfig, svc, store: RunStateStore, run_id: str, spec: DeploymentSpec):
    try:
        observed = with_retry(
            lambda: get_state(svc, spec, resume_edit_id=store.get_edit(run_id)),
            cfg.max_retries, cfg.backoff_cap_s)
    except Exception as e:
        handle_error(store, run_id, "read_state", e, _auth_hint(cfg, spec, []))
        if classify(e).error_class == ErrorClass.NOT_FOUND:
            raise PreconditionError(_HALT_MESSAGES[ErrorClass.NOT_FOUND]) from e
        raise
    store.set_edit(run_id, observed.edit_id)
    return observed, make_plan(cfg, spec, observed,
                               store.known_image_shas(spec.package_name))


def deploy(cfg: DeployConfig, spec: DeploymentSpec, store: RunStateStore | None = None,
           confirm=input) -> dict:
    """Runs the fixed deploy sequence (PRD §11). Returns {"status", "run_id", ...}.

    Held under this app's advisory lock end to end, so two concurrent deploys
    cannot both pass the idempotency guard and both publish."""
    store = store or RunStateStore(cfg.db_path)
    with app_lock(cfg.db_path, spec.package_name):
        return _deploy_locked(cfg, spec, store, confirm)


def _deploy_locked(cfg: DeployConfig, spec: DeploymentSpec, store: RunStateStore,
                   confirm) -> dict:
    spec_json = spec.model_dump_json()
    hash_ = spec_hash(spec_json)
    run_id = make_run_id(spec.package_name, hash_, spec.track.track)

    # 0. idempotent guard
    if store.completed(run_id):
        return {"status": store.result(run_id), "run_id": run_id}
    store.start_run(run_id, spec.package_name, hash_, spec_json)

    # 1. local validation — no store call. One ledger row PER rejected rule: each
    # names a different thing to fix, and collapsing them would hide all but one.
    try:
        validate_spec(cfg, spec)
    except ValidationHalt as e:
        for err in e.errors:
            record_halt(store, run_id, ErrorClass.VALIDATION, "validate_spec",
                        err.message, field=err.code)
        store.mark_status(run_id, "halted")
        raise

    # 2. read remote state (opens or resumes the ONE edit) + deterministic diff
    try:
        svc = make_client(cfg.service_account_json)
    except Exception as e:
        handle_error(store, run_id, "auth", e)     # a key file that never loaded
        raise
    observed, plan = _read(cfg, svc, store, run_id, spec)

    # 2a. a release that names a bundle nobody has can only fail, and it fails as a
    # 404 that reads like a missing app. Decided here, from state already read, so
    # no edit is spent and the reason names the actual fix.
    missing = unsatisfiable_version_codes(spec, observed, plan)
    if missing:
        _abandon(svc, store, run_id, spec.package_name, observed.edit_id)
        reason = (f"release on track {spec.track.track!r} points at version code(s) "
                  f"{', '.join(missing)}, which are not uploaded, and this run uploads no "
                  f"bundle — set release.aab_path to the bundle that carries them")
        record_halt(store, run_id, ErrorClass.NOT_FOUND, "version_codes", reason)
        store.mark_status(run_id, "halted")
        raise PreconditionError(reason)

    # 3. gate irreversible ops (prod / staged rollout)
    try:
        gate(plan, require_approval=cfg.require_approval, confirm=confirm)
    except Halt as e:
        _abandon(svc, store, run_id, spec.package_name, observed.edit_id)
        record_halt(store, run_id, ErrorClass.DECLINED,
                    ",".join(op.key for op in plan.irreversible_ops()) or None, str(e))
        store.mark_status(run_id, "halted")
        raise
    except Exception as e:
        # confirm() itself failed (no tty, closed stdin) — not a decline.
        _abandon(svc, store, run_id, spec.package_name, observed.edit_id)
        handle_error(store, run_id, "gate", e)
        raise

    # 4. Data Safety FIRST — separate POST, outside the edit's atomicity
    if plan.has("set_data_safety") and not store.done(run_id, "data_safety"):
        try:
            with_retry(lambda: client.set_data_safety(svc, spec.package_name, spec.data_safety),
                       cfg.max_retries, cfg.backoff_cap_s)
        except Exception as e:
            _abandon(svc, store, run_id, spec.package_name, observed.edit_id)
            handle_error(store, run_id, "data_safety", e, _auth_hint(cfg, spec, ["set_data_safety"]))
            raise
        store.mark(run_id, "data_safety")

    # 5-7: edit ops -> dry-run validate -> commit. A 409 (edit expired/concurrent) is
    # reconciled ONCE: abandon, re-read, re-plan, retry on a fresh edit (PRD §12).
    edit_id = observed.edit_id
    reviewed = False
    for attempt in range(2):
        try:
            for op in plan.edit_ops():
                if store.done(run_id, op.key):
                    continue
                with_retry(lambda op=op: execute_op(svc, spec.package_name, edit_id, op, store),
                           cfg.max_retries, cfg.backoff_cap_s)
                store.mark(run_id, op.key)
            # 6. DRY RUN, publishes nothing — idempotent, so a transient is retried
            # rather than throwing away every staged op.
            with_retry(lambda: client.validate_edit(svc, spec.package_name, edit_id),
                       cfg.max_retries, cfg.backoff_cap_s)
            # 6a. MANUAL REVIEW — everything is staged and Google accepted it; a human
            # approves before the commit publishes. Asked ONCE (the content is the same
            # on a conflict retry). Decline abandons the edit below: nothing published.
            if not reviewed:
                review_gate(plan, spec, require_approval=cfg.require_approval, confirm=confirm)
                reviewed = True
            # 7. atomic commit. NOT retried: a commit that landed but answered 5xx
            # would fail its retry with a confusing 400/404. Losing the edit is the
            # recoverable outcome — re-running the same spec rebuilds it.
            client.commit_edit(svc, spec.package_name, edit_id)
            store.mark(run_id, "committed")
            break
        except Halt:
            # Declined at review: nothing is published. A decision, not a store error.
            _abandon(svc, store, run_id, spec.package_name, edit_id)
            record_halt(store, run_id, ErrorClass.DECLINED,
                        ",".join(op.key for op in plan.edit_ops()) or None, "declined at review")
            store.mark_status(run_id, "halted")
            raise
        except Exception as e:
            _abandon(svc, store, run_id, spec.package_name, edit_id)
            if attempt == 0 and classify(e).error_class == ErrorClass.CONFLICT:
                observed, plan = _read(cfg, svc, store, run_id, spec)
                edit_id = observed.edit_id
                continue
            handle_error(store, run_id, None, e,
                         _auth_hint(cfg, spec, [op.kind for op in plan.edit_ops()]))
            raise

    store.mark_status(run_id, "committed")
    return {"status": "committed", "run_id": run_id, "edit_id": edit_id}
