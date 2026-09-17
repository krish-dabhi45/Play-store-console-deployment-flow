"""Execute a Plan: Data Safety -> edit ops -> dry-run validate -> commit
(PRD §11, §11A). The step SEQUENCE never changes; only which ops are emitted
varies (decided by plan.py's diff)."""
from __future__ import annotations

import logging

from ..config import DeployConfig
from ..errors import ErrorClass, LedgerEntry, classify
from ..gate import gate
from ..retry import with_retry
from ..runstate import RunStateStore, make_run_id, spec_hash
from ..spec import DeploymentSpec
from ..validate import ValidationHalt, validate_spec
from . import client
from .auth import make_client
from .plan import Op, make_plan
from .state import get_state

log = logging.getLogger(__name__)

_HALT_MESSAGES = {
    ErrorClass.AUTH: "AUTH: check the service account's Play Console permissions/scope.",
    ErrorClass.NOT_FOUND: (
        "NOT_FOUND: the app shell does not exist yet (or has no first bundle). "
        "Run `python -m playconsole` to create it first (PRD §22)."
    ),
}


class PreconditionError(RuntimeError):
    """P0: the app shell is missing — instruct the user to run playconsole create."""


def execute_op(svc, package_name: str, edit_id: str, op: Op) -> None:
    if op.kind == "upload_bundle":
        client.upload_bundle(svc, package_name, edit_id, op.payload["aab_path"])
    elif op.kind == "set_details":
        client.set_details(svc, package_name, edit_id, op.payload["details"])
    elif op.kind == "set_listing":
        client.set_listing(svc, package_name, edit_id, op.payload["listing"])
    elif op.kind == "set_images":
        p = op.payload
        client.replace_images(svc, package_name, edit_id, p["locale"], p["image_type"], p["paths"])
    elif op.kind == "set_track":
        client.set_track(svc, package_name, edit_id, op.payload["track"], op.payload["release"])
    else:
        raise ValueError(f"execute_op: unknown edit op kind {op.kind!r}")


def _abandon(svc, store: RunStateStore, run_id: str, package_name: str, edit_id: str) -> None:
    """Delete the edit so nothing is half-published. Never masks the caller's error."""
    try:
        client.delete_edit(svc, package_name, edit_id)
    except Exception as e:
        log.warning("could not delete edit %s (it will expire on its own): %s", edit_id, e)
    store.set_edit(run_id, None)


def handle_error(store: RunStateStore, run_id: str, op_key: str | None, exc: Exception) -> None:
    classified = classify(exc)
    if classified.error_class in (ErrorClass.DATA_REJECTED, ErrorClass.NOVEL):
        entry_id = store.add_ledger_entry(LedgerEntry(
            run_id=run_id, error_class=classified.error_class,
            http_status=classified.http_status, field=classified.field,
            google_reason=classified.google_reason, raw_detail=classified.raw_detail,
            op_key=op_key,
        ))
        log.error("halt: run=%s op=%s ledger=%s class=%s reason=%s", run_id, op_key,
                  entry_id, classified.error_class.value, classified.google_reason)
    else:
        log.error("halt: run=%s op=%s class=%s %s", run_id, op_key, classified.error_class.value,
                  _HALT_MESSAGES.get(classified.error_class, str(exc)))
    store.mark_status(run_id, "halted")


def _read(cfg: DeployConfig, svc, store: RunStateStore, run_id: str, spec: DeploymentSpec):
    try:
        observed = with_retry(
            lambda: get_state(svc, spec, resume_edit_id=store.get_edit(run_id)),
            cfg.max_retries, cfg.backoff_cap_s)
    except Exception as e:
        store.mark_status(run_id, "halted")
        if classify(e).error_class == ErrorClass.NOT_FOUND:
            raise PreconditionError(_HALT_MESSAGES[ErrorClass.NOT_FOUND]) from e
        raise
    store.set_edit(run_id, observed.edit_id)
    return observed, make_plan(cfg, spec, observed)


def deploy(cfg: DeployConfig, spec: DeploymentSpec, store: RunStateStore | None = None,
           confirm=input) -> dict:
    """Runs the fixed deploy sequence (PRD §11). Returns {"status", "run_id", ...}."""
    store = store or RunStateStore(cfg.db_path)
    spec_json = spec.model_dump_json()
    hash_ = spec_hash(spec_json)
    run_id = make_run_id(spec.package_name, hash_, spec.track.track)

    # 0. idempotent guard
    if store.completed(run_id):
        return {"status": store.result(run_id), "run_id": run_id}
    store.start_run(run_id, spec.package_name, hash_, spec_json)

    # 1. local validation — no store call
    try:
        validate_spec(cfg, spec)
    except ValidationHalt:
        store.mark_status(run_id, "halted")
        raise

    # 2. read remote state (opens or resumes the ONE edit) + deterministic diff
    svc = make_client(cfg.service_account_json)
    observed, plan = _read(cfg, svc, store, run_id, spec)

    # 3. gate irreversible ops (prod / staged rollout)
    try:
        gate(plan, require_approval=cfg.require_approval, confirm=confirm)
    except Exception:
        _abandon(svc, store, run_id, spec.package_name, observed.edit_id)
        store.mark_status(run_id, "halted")
        raise

    # 4. Data Safety FIRST — separate POST, outside the edit's atomicity
    posted_safety = False
    if plan.has("set_data_safety") and not store.done(run_id, "data_safety"):
        try:
            with_retry(lambda: client.set_data_safety(svc, spec.package_name, spec.data_safety),
                       cfg.max_retries, cfg.backoff_cap_s)
        except Exception as e:
            _abandon(svc, store, run_id, spec.package_name, observed.edit_id)
            handle_error(store, run_id, "data_safety", e)
            raise
        store.mark(run_id, "data_safety")
        posted_safety = True

    # 5-7. edit ops -> dry run -> commit. Empty edit_ops => nothing to commit.
    if not plan.edit_ops():
        _abandon(svc, store, run_id, spec.package_name, observed.edit_id)
        status = "committed" if posted_safety else "noop"
        store.mark_status(run_id, status)
        return {"status": status, "run_id": run_id}

    # A CONFLICT (409: edit expired / concurrent) is reconciled once: abandon,
    # re-read, re-plan, retry (PRD §12). Any other error halts.
    for attempt in range(2):
        edit_id = observed.edit_id
        op_key = None
        try:
            for op in plan.edit_ops():
                # Phase keys are per-edit: marks from an abandoned edit must not
                # skip work on a fresh one.
                op_key = f"{edit_id}:{op.key}"
                if store.done(run_id, op_key):
                    continue
                with_retry(lambda op=op: execute_op(svc, spec.package_name, edit_id, op),
                           cfg.max_retries, cfg.backoff_cap_s)
                store.mark(run_id, op_key)
            op_key = "validate"
            client.validate_edit(svc, spec.package_name, edit_id)   # DRY RUN, publishes nothing
            op_key = "commit"
            client.commit_edit(svc, spec.package_name, edit_id)     # atomic, irreversible
            break
        except Exception as e:
            _abandon(svc, store, run_id, spec.package_name, edit_id)
            if attempt == 0 and classify(e).error_class == ErrorClass.CONFLICT:
                observed, plan = _read(cfg, svc, store, run_id, spec)
                continue
            handle_error(store, run_id, op_key, e)
            raise

    store.mark(run_id, "committed")
    store.set_edit(run_id, None)
    store.mark_status(run_id, "committed")
    return {"status": "committed", "run_id": run_id, "edit_id": edit_id}
