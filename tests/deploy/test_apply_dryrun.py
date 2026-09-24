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

from .conftest import FakeSvc, http_error, make_spec, real_aab, real_screenshot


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
    real_aab(aab)
    real_screenshot(shot)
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


# ------------------------------------------------------- every halt is in the ledger
# `status --run-id` reads the ledger, so a halt that is only logged leaves a run
# that says "halted" and cannot say why. Each test below drives one halt path and
# asserts the reason outlived the process.


def test_a_403_at_validate_names_the_account_app_and_permissions(run, cfg, tmp_path, caplog):
    """2026-09-24, com.kerf.cutlist: created seconds earlier, edits.insert worked
    (account-level "View app information" covers new apps) and validate answered 403.
    The halt said only "check the service account's permissions"; it must name who
    was refused, on which app, and the app permission each staged step needs."""
    key = tmp_path / "sa.json"
    key.write_text('{"client_email": "deployer@proj.iam.gserviceaccount.com"}')
    svc = FakeSvc(_fresh_app(**{"edits.validate": http_error(403, "The caller does not have permission")}))
    with pytest.raises(Exception):
        run(svc, config=cfg.model_copy(update={"service_account_json": str(key)}))
    hint = next(r.getMessage() for r in caplog.records if "AUTH: Google refused" in r.getMessage())
    assert "deployer@proj.iam.gserviceaccount.com" in hint and "com.acme" in hint
    assert '"Manage store presence"' in hint and '"Release apps to testing tracks"' in hint
    assert "Release to production" not in hint                   # the spec's track is not production
    assert "commit" not in [p.split(".")[-1] for p in svc.paths()]


def test_an_auth_failure_reading_state_is_ledgered(run):
    svc = FakeSvc({"edits.insert": http_error(401, "caller lacks permission")})
    with pytest.raises(Exception):
        run(svc)

    store, run_id = run.store, _run_id(run.last_spec)
    assert store.result(run_id) == "halted"
    entries = store.ledger_for_run(run_id)
    assert [e.error_class.value for e in entries] == ["AUTH"]
    assert entries[0].http_status == 401
    assert entries[0].op_key == "read_state"
    assert "permission" in entries[0].google_reason


def test_a_missing_app_shell_is_ledgered_as_not_found(run):
    svc = FakeSvc({"edits.insert": http_error(404)})
    with pytest.raises(PreconditionError):
        run(svc)

    store, run_id = run.store, _run_id(run.last_spec)
    entries = store.ledger_for_run(run_id)
    assert [e.error_class.value for e in entries] == ["NOT_FOUND"]
    assert store.result(run_id) == "halted"


def test_an_exhausted_transient_is_ledgered(run):
    """Retries ran out. The run is over and the reason must survive it — TRANSIENT
    is not root-fixable, which is exactly why it used to be dropped."""
    svc = FakeSvc(_fresh_app(**{"edits.validate": http_error(503)}))
    with pytest.raises(Exception):
        run(svc)

    store, run_id = run.store, _run_id(run.last_spec)
    entries = store.ledger_for_run(run_id)
    assert [e.error_class.value for e in entries] == ["TRANSIENT"]
    assert entries[0].http_status == 503


def test_a_declined_gate_is_ledgered_with_the_ops_refused(run):
    svc = FakeSvc(_fresh_app())
    with pytest.raises(Halt):
        run(svc, spec=make_spec(track="production", status="completed"), confirm=lambda _: "n")

    store, run_id = run.store, _run_id(run.last_spec)
    entries = store.ledger_for_run(run_id)
    assert [e.error_class.value for e in entries] == ["DECLINED"]
    assert "set_track:production" in entries[0].op_key   # WHAT was refused, not just that


def test_a_local_validation_halt_ledgers_every_rejected_rule(run):
    """No store call happened, so there is no Google error to classify — the run
    must still record why it stopped, one row per rule, each with its code."""
    from deploy.validate import ValidationHalt

    svc = FakeSvc(_fresh_app())
    with pytest.raises(ValidationHalt):
        run(svc, spec=make_spec(title="Best Free Habits"))

    store, run_id = run.store, _run_id(run.last_spec)
    entries = store.ledger_for_run(run_id)
    assert entries and {e.error_class.value for e in entries} == {"VALIDATION"}
    assert all(e.op_key == "validate_spec" and e.field and e.google_reason for e in entries)
    assert store.result(run_id) == "halted"
    assert "edits.insert" not in svc.paths()            # halted before any store call


def test_a_missing_credential_file_is_ledgered_as_auth(cfg, tmp_path, monkeypatch):
    """The Gap-1 path seen from the ledger's side: deploy exits 3, and the run it
    started says AUTH rather than sitting at "running" with nothing recorded."""
    from deploy.executor import auth

    monkeypatch.setattr(apply, "make_client", auth.make_client)   # the real one
    store = RunStateStore(cfg.db_path)
    spec = make_spec()
    absent = str(tmp_path / "absent.json")
    with pytest.raises(Exception):
        deploy(cfg.model_copy(update={"service_account_json": absent}), spec,
               store=store, confirm=lambda _: "y")

    run_id = _run_id(spec)
    assert store.result(run_id) == "halted"
    entries = store.ledger_for_run(run_id)
    assert [e.error_class.value for e in entries] == ["AUTH"]
    assert entries[0].op_key == "auth" and absent in entries[0].google_reason


def test_status_reports_a_reason_for_every_halt(run):
    """The user-visible symptom in the report: status showed halted + ledger []."""
    svc = FakeSvc({"edits.insert": http_error(401)})
    with pytest.raises(Exception):
        run(svc)

    status = run.store.status(_run_id(run.last_spec))
    assert status["run"]["status"] == "halted"
    assert status["ledger"] and status["ledger"][0]["error_class"] == "AUTH"


def test_non_fixable_ledger_rows_are_not_proposed_as_root_fixes(run):
    """harden reads the same table, so the rows added here must not become bogus
    proposals: only DATA_REJECTED/NOVEL are root-fixable."""
    svc = FakeSvc({"edits.insert": http_error(401)})
    with pytest.raises(Exception):
        run(svc)

    entries = run.store.ledger_for_run(_run_id(run.last_spec))
    assert entries
    assert propose_for_run(entries) == []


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


# ------------------------------------------------------------------ abandoned-edit phases

def test_mid_op_conflict_reapplies_every_op_on_the_fresh_edit(run):
    """A 409 raised PART WAY through the ops abandons the edit, so everything
    already staged in it is gone from Google. The retry must re-apply all of it:
    skipping the "done" ops would commit an edit missing the bundle, details and
    listing while still reporting committed."""
    calls = {"n": 0}

    def tracks_update(_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise http_error(409, "edit expired")
        return {}

    svc = FakeSvc(_fresh_app(**{"edits.tracks.update": tracks_update}))
    assert run(svc)["status"] == "committed"

    p = svc.paths()
    assert p.count("edits.insert") == 2 and p.count("edits.delete") == 1
    for staged in ("edits.bundles.upload", "edits.details.patch", "edits.listings.update",
                   "edits.images.deleteall", "edits.tracks.update"):
        assert p.count(staged) == 2, f"{staged} was not re-applied on the fresh edit"
    assert p.count("edits.commit") == 1
    # Data Safety is its own POST, outside the edit: it really happened, so it is
    # NOT redone.
    assert p.count("applications.dataSafety") == 1


def test_abandoning_an_edit_clears_only_the_phases_that_lived_in_it(run, cfg):
    from deploy.executor.plan import NON_EDIT_PHASES
    svc = FakeSvc(_fresh_app(**{"edits.validate": http_error(400, "nope", field="title")}))
    with pytest.raises(Exception):
        run(svc)
    store, run_id = run.store, _run_id(run.last_spec)
    left = {row["phase"] for row in store.status(run_id)["phases"]}
    assert left == set(NON_EDIT_PHASES) & left            # nothing edit-scoped survived
    assert "set_listing:en-US" not in left and "upload_bundle" not in left
    assert store.done(run_id, "data_safety")               # the separate POST stands


def test_crash_resume_does_not_clear_phases(run):
    """The counterpart: a crash leaves the edit ALIVE, so its staged ops are still
    there and must not be redone. Only abandoning clears."""
    def set_track(_kw):
        raise Crash()

    with pytest.raises(Crash):
        run(FakeSvc(_fresh_app(**{"edits.tracks.update": set_track})))
    store, run_id = run.store, _run_id(run.last_spec)
    assert store.done(run_id, "set_listing:en-US")
    assert store.done(run_id, "upload_bundle")


def test_a_transient_at_the_dry_run_is_retried_not_thrown_away(run):
    """edits.validate publishes nothing and is idempotent, so a 503 there must not
    cost the whole edit."""
    calls = {"n": 0}

    def validate(_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise http_error(503, "backend hiccup")
        return {}

    svc = FakeSvc(_fresh_app(**{"edits.validate": validate}))
    assert run(svc)["status"] == "committed"
    p = svc.paths()
    assert p.count("edits.validate") == 2 and p.count("edits.insert") == 1
    assert p.count("edits.delete") == 0 and p.count("edits.commit") == 1


# ------------------------------------------------------------------ one deploy at a time

def test_a_second_concurrent_deploy_of_the_same_app_is_refused(run, cfg, tmp_path):
    """The idempotency guard reads the run status once, instantly, while the run
    itself takes minutes — so two processes would both pass it and both publish.
    The lock is what actually closes that window."""
    from deploy.lock import DeployLocked, app_lock

    svc = FakeSvc(_fresh_app())
    with app_lock(cfg.db_path, "com.acme.habits"):
        with pytest.raises(DeployLocked, match="already running"):
            run(svc)
    assert svc.paths() == []                  # refused before any store call
    assert run(svc)["status"] == "committed"  # released, so the next one proceeds


def test_the_lock_is_per_app_not_global(run, cfg):
    from deploy.lock import app_lock
    with app_lock(cfg.db_path, "com.other.app"):
        assert run(FakeSvc(_fresh_app()))["status"] == "committed"


def test_a_real_second_process_is_refused_not_just_a_second_thread(cfg, tmp_path):
    """flock is held by the OS against other PROCESSES; an in-process test could
    pass on a lock that is only a Python object. This spawns a real one."""
    import subprocess
    import sys
    import textwrap

    from deploy.lock import app_lock

    probe = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(tmp_path.parents[0] and __import__("pathlib").Path.cwd())!r})
        from deploy.lock import DeployLocked, app_lock
        try:
            with app_lock({cfg.db_path!r}, "com.acme.habits"):
                print("ACQUIRED")
        except DeployLocked as e:
            print("REFUSED")
    """)
    with app_lock(cfg.db_path, "com.acme.habits"):
        out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                             timeout=60)
        assert out.stdout.strip() == "REFUSED", (out.stdout, out.stderr)
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "ACQUIRED", (out.stdout, out.stderr)


def test_the_cli_reports_a_held_lock_as_exit_3(cfg, tmp_path, monkeypatch, capsys):
    import deploy.cli as cli
    from deploy.lock import app_lock

    spec_path = tmp_path / "spec.json"
    spec_path.write_text(make_spec().model_dump_json())
    monkeypatch.setattr(cli, "load_config", lambda env: cfg)
    with app_lock(cfg.db_path, "com.acme.habits"):
        assert cli.main(["deploy", "--spec", str(spec_path), "--yes"]) == 3
    assert "already running" in capsys.readouterr().err


# ------------------------------------------------------------------ image identity

def test_images_are_not_reuploaded_when_play_re_encodes_them(cfg, tmp_path, monkeypatch):
    """Google documents Image.sha256 only as "a sha256 hash of the image" and Play
    re-encodes some uploads, so the stored hash need not equal the file's. The
    mapping is learned from the upload response: an app whose images Play rewrites
    uploads once and is a noop thereafter, instead of deleteall+uploading forever."""
    import hashlib

    from deploy.executor.apply import deploy
    from deploy.runstate import RunStateStore

    shot = tmp_path / "1.png"
    real_screenshot(shot)
    local_sha = hashlib.sha256(shot.read_bytes()).hexdigest()
    REENCODED = "f" * 64
    assert REENCODED != local_sha

    store = RunStateStore(cfg.db_path)
    spec = make_spec(images={"en-US": {"phoneScreenshots": [str(shot)]}})
    remote_state = {"images": []}

    def upload(_kw):
        remote_state["images"] = [{"id": "img1", "sha256": REENCODED}]
        return {"image": {"id": "img1", "sha256": REENCODED}}

    def make_svc():
        # the app already holds the release's bundle: this spec uploads none, so
        # without it the version-code precondition halts before any image work.
        return FakeSvc({**_fresh_app(**{"edits.bundles.list": {"bundles": [{"versionCode": 42}]}}),
                        "edits.images.list": lambda _kw: {"images": list(remote_state["images"])},
                        "edits.images.upload": upload})

    svc1 = make_svc()
    monkeypatch.setattr(apply, "make_client", lambda _: svc1)
    assert deploy(cfg, spec, store=store, confirm=lambda _: "y")["status"] == "committed"
    assert "edits.images.upload" in svc1.paths()
    assert store.known_image_shas("com.acme.habits") == {local_sha: REENCODED}

    # a DIFFERENT spec for the same app (new run id, so no idempotency shortcut)
    # whose images are unchanged: the learned mapping must make it a noop.
    svc2 = make_svc()
    monkeypatch.setattr(apply, "make_client", lambda _: svc2)
    moved = spec.model_copy(update={"details": spec.details.model_copy(
        update={"contact_phone": "+1 555 0100"})})
    assert deploy(cfg, moved, store=store, confirm=lambda _: "y")["status"] == "committed"
    assert "edits.images.upload" not in svc2.paths()
    assert "edits.images.deleteall" not in svc2.paths()
    assert "edits.details.patch" in svc2.paths()        # the real change still ships


def test_a_changed_image_file_is_still_detected_after_the_mapping_is_learned(cfg, tmp_path, monkeypatch):
    from deploy.executor.plan import images_differ
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    a.write_bytes(b"AAA")
    b.write_bytes(b"BBB")
    import hashlib
    sha_a = hashlib.sha256(b"AAA").hexdigest()
    known = {sha_a: "remote-a"}
    assert images_differ([str(a)], ["remote-a"], known) is False   # unchanged
    assert images_differ([str(b)], ["remote-a"], known) is True    # swapped file
    assert images_differ([str(a)], [], known) is True              # nothing remote
    assert images_differ([str(a)], ["remote-a"], {}) is True       # not yet learned


# ------------------------------------------------------------------ preflight

@pytest.fixture
def preflight(cfg, tmp_path, monkeypatch):
    import deploy.cli as cli
    aab, shot = tmp_path / "app.aab", tmp_path / "1.png"
    real_aab(aab)
    real_screenshot(shot)
    spec = make_spec().model_copy(update={
        "aab_path": str(aab), "images": {"en-US": {"phoneScreenshots": [str(shot)]}}})
    path = tmp_path / "spec.json"
    path.write_text(spec.model_dump_json())
    monkeypatch.setattr(cli, "load_config", lambda env: cfg)

    def _run(svc):
        monkeypatch.setattr("deploy.executor.auth.make_client", lambda _: svc)
        return cli.main(["preflight", "--spec", str(path)])
    return _run


def test_preflight_validates_against_google_and_never_publishes(preflight, capsys):
    svc = FakeSvc(_fresh_app())
    assert preflight(svc) == 0
    p = svc.paths()
    assert "edits.validate" in p                       # Google's own dry run ran
    assert "edits.commit" not in p                     # nothing published
    assert "applications.dataSafety" not in p          # no legal declaration posted
    assert p[-1] == "edits.delete"                     # the edit is always dropped
    assert "PREFLIGHT OK" in capsys.readouterr().out


def test_preflight_reports_googles_rejection_with_the_field(preflight, capsys):
    svc = FakeSvc(_fresh_app(**{
        "edits.validate": http_error(400, "Title is too long", field="listing.title")}))
    assert preflight(svc) == 2
    err = capsys.readouterr().err
    assert "DATA_REJECTED: Title is too long" in err and "field: listing.title" in err
    assert "edits.delete" in svc.paths()                # still cleaned up


def test_preflight_deletes_the_edit_even_when_an_op_explodes(preflight, capsys):
    svc = FakeSvc(_fresh_app(**{"edits.tracks.update": http_error(500, "boom")}))
    assert preflight(svc) == 1
    assert svc.paths()[-1] == "edits.delete"
    assert "edits.commit" not in svc.paths()


def test_preflight_reports_a_missing_key_as_auth(cfg, tmp_path, monkeypatch, capsys):
    import deploy.cli as cli
    path = tmp_path / "spec.json"
    path.write_text(make_spec().model_dump_json())
    monkeypatch.setattr(cli, "load_config",
                        lambda env: cfg.model_copy(update={"service_account_json": ""}))
    assert cli.main(["preflight", "--spec", str(path)]) == 3
    assert "AUTH" in capsys.readouterr().err


# ------------------------------------------------- manual review gate (6a: before commit)

def test_review_gate_prompts_after_the_dry_run_and_before_commit(run, capsys):
    """The human sees what will go live only once Google has accepted it: the
    prompt lands after edits.validate and before edits.commit."""
    asked = {"paths": None}
    svc = FakeSvc(_fresh_app())

    def confirm(_prompt):
        asked["paths"] = list(svc.paths())
        return "y"

    assert run(svc, confirm=confirm)["status"] == "committed"
    p = asked["paths"]
    assert "edits.validate" in p and "edits.commit" not in p
    assert "READY TO PUBLISH" in capsys.readouterr().err


def test_declining_the_review_publishes_nothing(run):
    from deploy.gate import Halt
    svc = FakeSvc(_fresh_app())
    with pytest.raises(Halt):
        run(svc, confirm=lambda _: "n")
    p = svc.paths()
    assert "edits.validate" in p and "edits.commit" not in p and "edits.delete" in p
    assert run.store.result(_run_id(run.last_spec)) == "halted"
    assert [e.error_class.value for e in run.store.ledger_for_run(_run_id(run.last_spec))] == ["DECLINED"]


def test_require_approval_off_skips_the_review_gate(run, cfg, capsys):
    def boom(_):
        raise AssertionError("review gate must not prompt when approval is off")
    svc = FakeSvc(_fresh_app())
    assert run(svc, config=cfg.model_copy(update={"require_approval": False}),
               confirm=boom)["status"] == "committed"
    assert "READY TO PUBLISH" not in capsys.readouterr().err


def test_a_conflict_at_commit_does_not_ask_for_review_twice(run):
    prompts, commits = {"n": 0}, {"n": 0}

    def commit(_kw):
        commits["n"] += 1
        if commits["n"] == 1:
            raise http_error(409, "edit expired")
        return {}

    def confirm(_):
        prompts["n"] += 1
        return "y"

    assert run(FakeSvc({**_fresh_app(), "edits.commit": commit}), confirm=confirm)["status"] == "committed"
    assert commits["n"] == 2 and prompts["n"] == 1


# ------------------------------------------- release naming a bundle nobody has (2a)

def test_a_bundleless_release_on_a_fresh_app_skips_the_release_and_deploys_the_rest(
        cfg, tmp_path, monkeypatch):
    """No aab, and the version codes are not on the store: there is no releasable
    bundle, so this is a store-listing/details update. The run deploys details and
    listing (and Data Safety) and leaves the track alone — it does NOT send a release
    that would 404 at commit, and it does NOT halt. Calls deploy() directly: the `run`
    fixture force-adds an aab, which would upload a bundle and make this a real
    release."""
    svc = FakeSvc(_fresh_app())               # fresh app: no bundles on the store
    monkeypatch.setattr(apply, "make_client", lambda _: svc)
    store = RunStateStore(str(tmp_path / "runs.db"))
    spec = make_spec()                        # version_codes [42], aab_path None
    result = deploy(cfg, spec, store=store, confirm=lambda _: "y")
    assert result["status"] == "committed"            # details/listing were published
    p = svc.paths()
    assert "edits.bundles.upload" not in p            # nothing to upload
    assert "edits.tracks.update" not in p             # the release was skipped, not sent
    assert "edits.commit" in p                        # but the listing/details did commit
