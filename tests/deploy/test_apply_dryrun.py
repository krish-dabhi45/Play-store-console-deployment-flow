"""Deploy algorithm (PRD §11) against a fake store — covers DoD §20 items 1, 3-6 —
plus the live dry-run integration test (§19), which is gated behind
PLAY_LIVE_DRYRUN=1 and NEVER commits or posts Data Safety."""
import os

import pytest
from googleapiclient.errors import HttpError

from deploy.executor import apply, client
from deploy.executor.apply import PreconditionError, deploy
from deploy.gate import Halt
from deploy.harden import propose_for_run
from deploy.runstate import RunStateStore

from .conftest import FakeSvc, http_error, make_spec


def _fresh_app(**extra):
    # Fresh shell: no listings, no bundles, empty track (404 from tracks.get).
    return {"edits.details.get": {}, "edits.listings.list": {"listings": []},
            "edits.bundles.list": {"bundles": []}, "edits.tracks.get": http_error(404), **extra}


@pytest.fixture
def run(cfg, tmp_path, monkeypatch):
    aab, shot = tmp_path / "app.aab", tmp_path / "1.png"
    aab.write_bytes(b"aab")
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    store = RunStateStore(cfg.db_path)

    def _run(svc, spec=None, config=None, confirm=lambda _: "y"):
        monkeypatch.setattr(apply, "make_client", lambda _: svc)
        spec = (spec or make_spec()).model_copy(update={
            "aab_path": str(aab), "images": {"en-US": {"phoneScreenshots": [str(shot)]}}})
        return deploy(config or cfg, spec, store=store, confirm=confirm)

    _run.store = store
    return _run


def test_internal_deploy_commits_then_rerun_is_noop(run):  # DoD 1
    svc = FakeSvc(_fresh_app())
    result = run(svc)
    assert result["status"] == "committed"
    p = svc.paths()
    assert p.index("applications.dataSafety") < p.index("edits.bundles.upload")  # before any staged write
    writes = [x for x in p if x.split(".")[-1] in ("upload", "patch", "update", "deleteall")]
    assert writes == ["edits.bundles.upload", "edits.details.patch", "edits.listings.update",
                      "edits.images.deleteall", "edits.images.upload", "edits.tracks.update"]
    assert p[-2:] == ["edits.validate", "edits.commit"]                    # dry run, then commit

    again = FakeSvc(_fresh_app())
    assert run(again)["status"] == "committed"
    assert again.calls == []   # idempotent: no store call at all


def test_data_error_at_validate_halts_deletes_edit_and_ledgers(run):  # DoD 3 + 4
    svc = FakeSvc(_fresh_app(**{"edits.validate": http_error(400, "Title too long", "listings.title")}))
    with pytest.raises(HttpError):
        run(svc)
    assert "edits.commit" not in svc.paths()
    assert svc.paths()[-1] == "edits.delete"

    run_id = next(iter(_run_ids(run.store)))
    assert run.store.result(run_id) == "halted"
    [entry] = run.store.ledger_for_run(run_id)
    assert (entry.error_class.value, entry.field, entry.op_key) == ("DATA_REJECTED", "listings.title", "validate")

    [proposal] = propose_for_run([entry], run.store.get_spec_json(run_id))
    assert proposal.target == "deploy/spec.py:Listing.title"
    assert "max_length to at most 21" in proposal.change   # rejected title is 22 chars
    # The generated regression test runs, and FAILS until the root fix is merged.
    ns = {}
    exec(proposal.test, ns)
    with pytest.raises(pytest.fail.Exception):
        ns[f"test_regression_ledger_{entry.id}"]()


class Crash(BaseException):
    """A process death: bypasses `except Exception`, so the edit is left open."""


def test_crash_after_listing_resumes_same_edit_without_redoing(run):  # DoD 5 + 6
    crashed = []

    def set_track(_kw):
        if not crashed:
            crashed.append(1)
            raise Crash()
        return {}

    svc = FakeSvc(_fresh_app(**{"edits.tracks.update": set_track}))
    with pytest.raises(Crash):
        run(svc)
    assert run(svc)["status"] == "committed"

    p = svc.paths()
    assert p.count("edits.insert") == 1              # resumed the same edit
    assert p.count("edits.listings.update") == 1     # set_listing not redone
    assert p.count("applications.dataSafety") == 1   # Data Safety idempotent
    assert p.count("edits.commit") == 1


def test_conflict_is_reconciled_once_on_a_fresh_edit(run):
    tries = []

    def commit(_kw):
        tries.append(1)
        return http_error(409) if len(tries) == 1 else {}

    svc = FakeSvc(_fresh_app(**{"edits.commit": commit}))
    assert run(svc)["status"] == "committed"
    p = svc.paths()
    assert p.count("edits.insert") == 2
    assert p.count("edits.listings.update") == 2     # fresh edit => ops re-applied


def test_declined_gate_abandons_before_any_write(run, cfg):
    prod = cfg.model_copy(update={"target_track": "production"})
    svc = FakeSvc(_fresh_app())
    with pytest.raises(Halt):
        run(svc, spec=make_spec(track="production"), config=prod, confirm=lambda _: "n")
    assert "applications.dataSafety" not in svc.paths()
    assert svc.paths()[-1] == "edits.delete"


def test_missing_app_shell_says_run_playconsole(run):
    with pytest.raises(PreconditionError, match="playconsole"):
        run(FakeSvc({"edits.insert": http_error(404)}))


def _run_ids(store):
    with store._connect() as conn:
        return [r["run_id"] for r in conn.execute("SELECT run_id FROM runs")]


@pytest.mark.skipif(os.environ.get("PLAY_LIVE_DRYRUN") != "1",
                    reason="live: set PLAY_LIVE_DRYRUN=1 + a .env with a real SA on a TEST package")
def test_live_dry_run_never_commits():
    from deploy.config import load_config
    from deploy.executor.auth import make_client
    from deploy.executor.apply import execute_op
    from deploy.executor.plan import make_plan
    from deploy.executor.state import get_state
    from deploy.spec import DeploymentSpec

    cfg = load_config()
    with open(os.environ["PLAY_LIVE_SPEC"]) as f:
        spec = DeploymentSpec.model_validate_json(f.read())
    svc = make_client(cfg.service_account_json)
    observed = get_state(svc, spec)
    try:
        for op in make_plan(cfg, spec, observed).edit_ops():
            execute_op(svc, spec.package_name, observed.edit_id, op)
        client.validate_edit(svc, spec.package_name, observed.edit_id)
    finally:
        client.delete_edit(svc, spec.package_name, observed.edit_id)
