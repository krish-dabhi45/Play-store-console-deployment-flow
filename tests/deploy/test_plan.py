import hashlib

from deploy.aggregator import aggregate
from deploy.executor.client import details_to_body
from deploy.executor.plan import make_plan
from deploy.executor.state import ObservedState
from deploy.spec import PlayInput

from .conftest import make_spec, real_aab, real_icon, real_feature_graphic, real_png, real_screenshot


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
    return real_aab(tmp_path / "app.aab")


def test_fresh_app_plans_every_op_in_fixed_order(cfg, tmp_path):
    shot = tmp_path / "1.png"
    shot.write_bytes(b"png")
    spec = make_spec(aab_path=_aab(tmp_path), images={"en-US": {"phoneScreenshots": [str(shot)]}})
    plan = make_plan(cfg, spec, _observed())
    assert [op.key for op in plan.ops] == [
        "data_safety", "upload_bundle", "set_details", "set_listing:en-US",
        "set_images:en-US:phoneScreenshots", "set_track:internal", "committed"]
    assert not plan.irreversible_ops()   # internal, full rollout => gate auto-passes


def test_all_five_store_listing_asset_sections_deploy_in_console_order(cfg, tmp_path):
    """Every Store listing visual-asset section — Common visual assets (app icon,
    feature graphic), Phone screenshots, Tablet 7-inch and 10-inch — flows input ->
    aggregator -> plan as its own set_images op, in the order the console lays them
    out. Real image bytes, real validators; nothing here is phone-screenshots-only."""
    media = {
        "icon": real_icon(tmp_path / "icon.png"),
        "featureGraphic": real_feature_graphic(tmp_path / "feature.png"),
        "phoneScreenshots": [real_screenshot(tmp_path / "p1.png"), real_screenshot(tmp_path / "p2.png")],
        "sevenInchScreenshots": [real_png(tmp_path / "t7.png", 1200, 1920)],
        "tenInchScreenshots": [real_png(tmp_path / "t10.png", 1600, 2560)],
    }
    raw = {
        "app": {"package_name": "com.acme.habits", "name": "Habits", "default_locale": "en-US"},
        "concept": {"pitch": "A habit tracker."}, "contact": {"email": "d@a.com"},
        "release": {"version_codes": [1]}, "media": media,
    }
    inp = PlayInput.model_validate(raw)
    prose = {"en-US": {"title": "Habits", "shortDescription": "Track habits daily.",
                       "description": "A private offline habit tracker. " * 12, "whatsNew": ""}}
    spec = aggregate(inp, prose)

    image_ops = [op.key for op in make_plan(cfg, spec, _observed()).ops if op.kind == "set_images"]
    assert image_ops == [
        "set_images:en-US:icon",                 # Common visual assets
        "set_images:en-US:featureGraphic",
        "set_images:en-US:phoneScreenshots",     # Phone
        "set_images:en-US:sevenInchScreenshots", # Tablet 7"
        "set_images:en-US:tenInchScreenshots",   # Tablet 10"
    ]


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
    # code 42 is already on the store, so the release is satisfiable without an
    # upload: a diff in notes/status plans set_track (a promote-an-existing-code run).
    observed = _observed(spec, bundles={"42"})
    assert make_plan(cfg, make_spec(release_notes={}), observed).has("set_track")
    assert make_plan(cfg, make_spec(status="draft"), observed).has("set_track")


def test_production_and_staged_rollout_are_irreversible(cfg):
    prod = make_plan(cfg, make_spec(track="production"), _observed(bundles={"42"}))
    assert {op.kind for op in prod.irreversible_ops()} == {"set_track", "commit"}

    staged = make_plan(cfg, make_spec(status="inProgress", user_fraction=0.1),
                       _observed(bundles={"42"}))
    assert [op.kind for op in staged.irreversible_ops()] == ["set_track"]


def test_a_listing_only_production_commit_is_reversible_not_irreversible(cfg):
    """A store-listing change on production publishes NO release (no bundle), so its
    commit is a reversible edit — it must not be flagged IRREVERSIBLE or carry the
    release-grade gate. Only a commit that publishes a release to production does."""
    # production, no aab, code not on store -> set_track is skipped, only set_listing commits
    plan = make_plan(cfg, make_spec(track="production", title="New title"), _observed())
    assert not plan.has("set_track")
    assert plan.has("commit")
    assert plan.irreversible_ops() == []          # nothing irreversible: pure listing edit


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


def test_a_missing_key_file_is_AUTH_exit_3_in_both_commands(cfg, tmp_path, monkeypatch, capsys):
    """The first-time state: PLAY_SERVICE_ACCOUNT_JSON points at a key nobody has
    placed yet. That is auth SETUP, not a code bug and not "unexpected" — both
    commands must name the file and exit 3, never traceback and never exit 1."""
    import deploy.cli as cli

    spec_path = tmp_path / "spec.json"
    spec_path.write_text(make_spec(aab_path=_aab(tmp_path)).model_dump_json())
    absent = tmp_path / "secrets" / "play-service-account.json"
    monkeypatch.setattr(cli, "load_config",
                        lambda env: cfg.model_copy(update={"service_account_json": str(absent)}))

    for cmd in ("plan", "deploy"):
        assert cli.main([cmd, "--spec", str(spec_path), *(["--yes"] if cmd == "deploy" else [])]) == 3
        err = capsys.readouterr().err
        assert "error: AUTH:" in err
        assert str(absent) in err
        assert "PLAY_SERVICE_ACCOUNT_JSON" in err


def test_a_malformed_key_file_is_AUTH_not_a_traceback(cfg, tmp_path, monkeypatch, capsys):
    """A key file that exists but is not service-account JSON fails the same way:
    from_service_account_file raises ValueError, which is neither HttpError nor
    GoogleAuthError, so without CredentialError it would classify NOVEL."""
    import deploy.cli as cli

    spec_path = tmp_path / "spec.json"
    spec_path.write_text(make_spec(aab_path=_aab(tmp_path)).model_dump_json())
    key = tmp_path / "play-service-account.json"
    key.write_text("{ not json")
    monkeypatch.setattr(cli, "load_config",
                        lambda env: cfg.model_copy(update={"service_account_json": str(key)}))

    assert cli.main(["plan", "--spec", str(spec_path)]) == 3
    assert capsys.readouterr().err.startswith("error: AUTH:")


def test_an_unset_key_path_is_AUTH_exit_3(cfg, tmp_path, monkeypatch, capsys):
    """PLAY_SERVICE_ACCOUNT_JSON absent from .env entirely: config allows it
    (manufacture does not need it), so plan/deploy is where it must be caught."""
    import deploy.cli as cli

    spec_path = tmp_path / "spec.json"
    spec_path.write_text(make_spec(aab_path=_aab(tmp_path)).model_dump_json())
    monkeypatch.setattr(cli, "load_config",
                        lambda env: cfg.model_copy(update={"service_account_json": ""}))

    assert cli.main(["plan", "--spec", str(spec_path)]) == 3
    assert "PLAY_SERVICE_ACCOUNT_JSON is not set" in capsys.readouterr().err


# ------------------------------------------------------------------ the --spec gate

def _cli(monkeypatch, cfg):
    import deploy.cli as cli
    monkeypatch.setattr(cli, "load_config", lambda env: cfg)
    return cli


def test_a_missing_spec_file_is_reported_not_a_traceback(cfg, tmp_path, monkeypatch, capsys):
    cli = _cli(monkeypatch, cfg)
    for cmd in ("plan", "deploy"):
        assert cli.main([cmd, "--spec", str(tmp_path / "nope.json")]) == 2
        assert "SPEC BLOCKED spec: " in capsys.readouterr().err


def test_malformed_spec_json_is_reported_not_a_traceback(cfg, tmp_path, monkeypatch, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{ not json")
    cli = _cli(monkeypatch, cfg)
    assert cli.main(["plan", "--spec", str(bad)]) == 2
    assert "Invalid JSON" in capsys.readouterr().err


def test_a_schema_invalid_spec_names_every_missing_field(cfg, tmp_path, monkeypatch, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text('{"package_name": "com.acme.habits"}')
    cli = _cli(monkeypatch, cfg)
    assert cli.main(["plan", "--spec", str(bad)]) == 2
    err = capsys.readouterr().err
    for field in ("details", "listings", "track"):
        assert f"SPEC BLOCKED {field}: Field required" in err


def test_a_spec_with_data_safety_null_plans_no_data_safety_op(cfg, tmp_path):
    """What manufacture now produces must be deployable: data_safety null means
    the op is simply not emitted, not a crash and not an empty CSV posted."""
    spec = make_spec(aab_path=_aab(tmp_path)).model_copy(update={"data_safety": None})
    plan = make_plan(cfg, spec, _observed())
    assert not plan.has("set_data_safety")
    assert [op.key for op in plan.ops] == [
        "upload_bundle", "set_details", "set_listing:en-US", "set_track:internal", "committed"]
