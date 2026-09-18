"""Deploy algorithm (PRD §11) against a fake store — covers DoD §20 items 1, 3-6 —
plus the live dry-run integration test (§19), which is gated behind
PLAY_LIVE_DRYRUN=1 and NEVER commits or posts Data Safety."""
import os

import pytest

from deploy.executor import apply, client
from deploy.executor.apply import PreconditionError, deploy
from deploy.gate import Halt
from deploy.harden import propose_for_run
from deploy.runstate import RunStateStore, make_run_id, spec_hash
from deploy.validate import ValidationHalt

from .conftest import FakeSvc, http_error, make_spec


def _fresh_app(**extra):
    # Fresh shell: no listings, no bundles, empty track (404 from tracks.get).
    return {"edits.details.get": {}, "edits.listings.list": {"listings": []},
            "edits.bundles.list": {"bundles": []}, "edits.images.list": {"images": []},
            "edits.tracks.get": http_error(404), **extra}


def _run_id(spec):
    return make_run_id(spec.package_name, spec_hash(spec.model_dump_json()), spec.track.track)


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
        _run.last_spec = spec
        return deploy(config or cfg, spec, store=store, confirm=confirm)

    _run.store = store
    return _run


def test_internal_deploy_commits_then_rerun_is_noop(run):  # DoD 1
    svc = FakeSvc(_fresh_app())
    r = run(svc)
    assert r["status"] == "committed"

    p = svc.paths()
    assert p.index("applications.dataSafety") < p.index("edits.bundles.upload")  # before any staged write
    writes = [x for x in p if x.split(".")[-1] in ("upload", "patch", "update", "deleteall")]
    assert writes == ["edits.bundles.upload", "edits.details.patch", "edits.listings.update",
                      "edits.images.deleteall", "edits.images.upload", "edits.tracks.update"]
    assert p[-2:] == ["edits.validate", "edits.commit"]                    # dry run, then commit

    n = len(svc.paths())
    r2 = run(svc)                                                          # same store, same spec
    assert r2["status"] == "committed"
    assert len(svc.paths()) == n   # idempotent guard short-circuits: no new API calls


def test_data_error_at_validate_halts_deletes_edit_and_ledgers(run):  # DoD 3
    svc = FakeSvc(_fresh_app(**{"edits.validate": http_error(400, "title too long", field="title")}))
    with pytest.raises(Exception):
        run(svc)

    p = svc.paths()
    assert "edits.commit" not in p          # nothing published
    assert "edits.delete" in p               # edit abandoned

    store, run_id = run.store, _run_id(run.last_spec)
    assert store.result(run_id) == "halted"
    entries = store.ledger_for_run(run_id)
    assert len(entries) == 1 and entries[0].error_class.value == "DATA_REJECTED"
    assert entries[0].field == "title"

    proposals = propose_for_run(entries)  # DoD 4
    assert len(proposals) == 1
    assert "spec.py:title" in proposals[0].target
    assert proposals[0].rationale  # quotes Google's reason, for the hand-written fix
    # the run's spec is still recorded, so the regression test can be written against it
    assert store.get_spec_json(run_id)


class Crash(BaseException):
    """Not an Exception: simulates the process dying mid-run — no cleanup, edit not abandoned."""


def test_crash_after_listing_resumes_same_edit_without_redoing(run):  # DoD 5
    def set_track(_kw):
        raise Crash()

    with pytest.raises(Crash):
        run(FakeSvc(_fresh_app(**{"edits.tracks.update": set_track})))

    # second run: the edit was never abandoned, so it resumes the SAME edit and
    # skips set_listing (already marked done), then commits.
    svc2 = FakeSvc(_fresh_app())
    r = run(svc2)
    assert r["status"] == "committed"
    assert "edits.listings.update" not in svc2.paths()   # not redone
    assert "edits.insert" not in svc2.paths()             # reused the stored edit, no new one


def test_conflict_is_reconciled_once_on_a_fresh_edit(run):
    calls = {"n": 0}

    def commit(_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise http_error(409, "edit expired")
        return {}

    svc = FakeSvc(_fresh_app(**{"edits.commit": commit}))
    r = run(svc)
    assert r["status"] == "committed"
    assert svc.paths().count("edits.commit") == 2      # failed once, retried
    assert svc.paths().count("edits.insert") == 2      # on a fresh edit
    assert svc.paths().count("edits.delete") == 1      # the conflicted edit was abandoned


def test_declined_gate_abandons_before_any_write(run, cfg):  # DoD 6 (approval)
    svc = FakeSvc(_fresh_app())
    with pytest.raises(Halt):
        run(svc, spec=make_spec(track="production", status="completed"), confirm=lambda _: "n")

    p = svc.paths()
    assert "applications.dataSafety" not in p    # gate is before Data Safety
    assert not any(x.split(".")[-1] in ("update", "patch", "upload", "commit") for x in p)
    assert "edits.delete" in p                    # read edit abandoned


def test_missing_app_shell_says_run_playconsole(run):
    svc = FakeSvc({"edits.insert": http_error(404)})
    with pytest.raises(PreconditionError, match="playconsole"):
        run(svc)


@pytest.mark.skipif(not os.environ.get("PLAY_LIVE_DRYRUN"),
                    reason="live: set PLAY_LIVE_DRYRUN=1 + a .env with a real SA on a TEST package")
def test_live_dry_run_never_commits():
    """Opens a real edit, applies ops, runs edits.validate, then edits.delete —
    never commits, never posts Data Safety. Proves Google accepts the requests."""
    import json

    from deploy.config import load_config
    from deploy.executor.auth import make_client
    from deploy.executor.plan import make_plan
    from deploy.executor.state import get_state
    from deploy.spec import DeploymentSpec

    cfg = load_config()
    spec = DeploymentSpec.model_validate_json(open(os.environ["PLAY_LIVE_SPEC"]).read())
    svc = make_client(cfg.service_account_json)
    observed = get_state(svc, spec)
    try:
        for op in make_plan(cfg, spec, observed).edit_ops():
            apply.execute_op(svc, spec.package_name, observed.edit_id, op)
        client.validate_edit(svc, spec.package_name, observed.edit_id)
    finally:
        client.delete_edit(svc, spec.package_name, observed.edit_id)
