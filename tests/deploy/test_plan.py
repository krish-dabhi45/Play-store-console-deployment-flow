import hashlib

from deploy.executor.client import details_to_body
from deploy.executor.plan import make_plan
from deploy.executor.state import ObservedState

from .conftest import make_spec


def _observed(spec=None, bundles=(), images=None):
    return ObservedState(
        edit_id="e1",
        details=details_to_body(spec.details) if spec else {},
        listings=dict(spec.listings) if spec else {},
        tracks={spec.track.track: spec.track.release} if spec else {},
        bundle_version_codes=set(bundles),
        images=images or {},
    )


def _aab(tmp_path):
    p = tmp_path / "app.aab"
    p.write_bytes(b"aab")
    return str(p)


def test_fresh_app_plans_every_op_in_fixed_order(cfg, tmp_path):
    shot = tmp_path / "1.png"
    shot.write_bytes(b"png")
    spec = make_spec(aab_path=_aab(tmp_path), images={"en-US": {"phoneScreenshots": [str(shot)]}})
    plan = make_plan(cfg, spec, _observed())
    assert [op.key for op in plan.ops] == [
        "data_safety", "upload_bundle", "set_details", "set_listing:en-US",
        "set_images:en-US:phoneScreenshots", "set_track:internal", "committed"]
    assert not plan.irreversible_ops()   # internal, full rollout => gate auto-passes


def test_matching_remote_has_no_edit_ops(cfg, tmp_path):
    shot = tmp_path / "1.png"
    shot.write_bytes(b"png")
    spec = make_spec(aab_path=_aab(tmp_path), images={"en-US": {"phoneScreenshots": [str(shot)]}})
    sha = hashlib.sha256(b"png").hexdigest()
    plan = make_plan(cfg, spec, _observed(spec, bundles={"42"},
                                          images={("en-US", "phoneScreenshots"): [sha]}))
    assert not plan.edit_ops()
    assert [op.kind for op in plan.ops] == ["set_data_safety"]  # no read endpoint => always


def test_only_what_changed_is_planned(cfg, spec):
    observed = _observed(spec)
    assert [op.key for op in make_plan(cfg, make_spec(title="New Title"), observed).edit_ops()] == [
        "set_listing:en-US"]
    moved = spec.model_copy(update={"details": spec.details.model_copy(update={"contact_phone": "+1 555"})})
    assert [op.key for op in make_plan(cfg, moved, observed).edit_ops()] == ["set_details"]


def test_image_order_change_is_a_change(cfg, tmp_path):
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    a.write_bytes(b"A")
    b.write_bytes(b"B")
    spec = make_spec(images={"en-US": {"phoneScreenshots": [str(a), str(b)]}})
    remote = [hashlib.sha256(x).hexdigest() for x in (b"B", b"A")]
    plan = make_plan(cfg, spec, _observed(spec, images={("en-US", "phoneScreenshots"): remote}))
    assert [op.kind for op in plan.edit_ops()] == ["set_images"]


def test_release_diff_compares_status_and_notes(cfg, spec):
    observed = _observed(spec)
    assert make_plan(cfg, make_spec(release_notes={}), observed).has("set_track")
    assert make_plan(cfg, make_spec(status="draft"), observed).has("set_track")


def test_production_and_staged_rollout_are_irreversible(cfg):
    prod = make_plan(cfg, make_spec(track="production"), _observed())
    assert {op.kind for op in prod.irreversible_ops()} == {"set_track", "commit"}

    staged = make_plan(cfg, make_spec(status="inProgress", user_fraction=0.1), _observed())
    assert [op.kind for op in staged.irreversible_ops()] == ["set_track"]


def test_plan_cli_reports_a_credential_auth_failure_instead_of_a_traceback(
        cfg, tmp_path, monkeypatch, capsys):
    """A bad/deleted SA key fails at token refresh (RefreshError). cmd_plan must
    report it as AUTH and exit 3, not leak a traceback (exit 1)."""
    import deploy.cli as cli
    from google.auth.exceptions import RefreshError

    spec_path = tmp_path / "spec.json"
    spec_path.write_text(make_spec().model_dump_json())

    monkeypatch.setattr(cli, "load_config", lambda env: cfg)
    monkeypatch.setattr("deploy.executor.auth.make_client", lambda sa: object())
    def refresh_boom(svc, spec):
        raise RefreshError("invalid_grant: Invalid grant: account not found")
    monkeypatch.setattr(cli, "get_state", refresh_boom)

    code = cli.main(["plan", "--spec", str(spec_path)])
    err = capsys.readouterr().err
    assert code == 3
    assert err.startswith("error: AUTH:")
