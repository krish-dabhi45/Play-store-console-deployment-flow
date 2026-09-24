"""The `run` sequencing contract, with every stage stubbed.

test_e2e_flow.py drives `run` through the real stages; this file asserts the
runner's own rules in isolation: the order, that each stage's output reaches the
next, that the first non-zero exit stops everything after it, that the failing
stage's code is what `run` returns — and the app stage's own rule, that a shell is
created only when Google says it is missing.
"""
from types import SimpleNamespace

import pytest

import deploy.cli as cli
from deploy.spec import PlayInput

INPUT = PlayInput.model_validate({
    "app": {"package_name": "com.acme.habits", "name": "Habits", "default_locale": "en-US"},
    "concept": {"pitch": "A habit tracker."},
    "contact": {"email": "dev@acme.com"},
    "release": {"version_codes": [1]},
})


@pytest.fixture
def stages(cfg, tmp_path, monkeypatch):
    """Replaces every stage with a recorder. Exit codes are set per test."""
    spec_out = tmp_path / "manufactured.json"
    spec_out.write_text("{}")
    calls, codes = [], {}

    monkeypatch.setattr(cli, "load_config", lambda env: cfg)
    monkeypatch.setattr(cli, "load_input", lambda path, c, **kw: INPUT)

    def app(c, env, inp):
        calls.append(("app", inp.app.package_name))
        return codes.get("app", 0)

    def manufacture(c, inp, out):
        calls.append(("manufacture", out))
        code = codes.get("manufacture", 0)
        return (code, spec_out if code == 0 else None)

    def plan(ns):
        calls.append(("plan", ns.spec))
        return codes.get("plan", 0)

    def deploy(ns):
        calls.append(("deploy", ns.spec, ns.yes))
        return codes.get("deploy", 0)

    monkeypatch.setattr(cli, "_ensure_app", app)
    monkeypatch.setattr(cli, "_manufacture", manufacture)
    monkeypatch.setattr(cli, "cmd_plan", plan)
    monkeypatch.setattr(cli, "cmd_deploy", deploy)

    def go(*argv, **stage_codes):
        codes.update(stage_codes)
        return cli.main(["run", "--input", "in.json", *argv])

    go.calls = calls
    go.spec_out = spec_out
    return go


def test_the_app_stage_is_part_of_the_default_sequence(stages):
    """No flag to remember: a first-ever deploy must not die on Google's 404
    because the operator did not know a shell had to exist. It sits AFTER
    manufacture so an irreversible, quota-limited create is never spent on a
    listing that then fails to build."""
    assert stages("--yes") == 0
    assert [c[0] for c in stages.calls] == ["manufacture", "app", "plan", "deploy"]
    assert stages.calls[1][1] == "com.acme.habits"      # package fed from the input file


def test_plan_only_still_ensures_the_app(stages):
    assert stages("--plan-only") == 0
    assert [c[0] for c in stages.calls] == ["manufacture", "app", "plan"]


def test_from_spec_skips_manufacture_and_uses_the_given_spec(stages, tmp_path):
    """The dashboard's generate-then-edit path: a spec whose LLM prose was edited is
    handed to `run --from-spec`, so manufacture is skipped and app/plan/deploy run
    against exactly that spec — not a freshly re-manufactured one."""
    edited = tmp_path / "edited.json"
    edited.write_text("{}")
    assert stages("--from-spec", str(edited), "--yes") == 0
    assert [c[0] for c in stages.calls] == ["app", "plan", "deploy"]     # no manufacture
    by_stage = {c[0]: c for c in stages.calls}
    assert by_stage["plan"][1] == str(edited) and by_stage["deploy"][1] == str(edited)


def test_from_spec_that_does_not_exist_is_a_clean_error(stages):
    assert stages("--from-spec", "/no/such/spec.json", "--yes") == 2
    assert stages.calls == []                                            # nothing ran


def test_plan_and_deploy_get_the_path_manufacture_wrote(stages):
    assert stages("--yes") == 0
    by_stage = {c[0]: c for c in stages.calls}
    assert by_stage["plan"][1] == str(stages.spec_out)
    assert by_stage["deploy"] == ("deploy", str(stages.spec_out), True)   # --yes too


@pytest.mark.parametrize("failing,code,ran,skipped", [
    ("manufacture", 2, ["manufacture"], ["app", "plan", "deploy"]),
    ("app", 3, ["manufacture", "app"], ["plan", "deploy"]),
    ("plan", 3, ["manufacture", "app", "plan"], ["deploy"]),
    ("deploy", 4, ["manufacture", "app", "plan", "deploy"], []),
])
def test_the_first_non_zero_stops_the_sequence(stages, capsys, failing, code, ran, skipped):
    assert stages("--yes", **{failing: code}) == code
    assert [c[0] for c in stages.calls] == ran
    err = capsys.readouterr().err
    assert f"({failing}), exit {code}" in err
    if skipped:
        assert f"did not run: {', '.join(skipped)}" in err
    else:
        assert "did not run:" not in err


def test_a_blocked_input_stops_before_the_irreversible_create(stages, monkeypatch, capsys):
    from deploy.listing_text import Finding

    def blocked(path, c, *, full_run=False):
        assert full_run, "run must check what the app stage needs (privacy policy) up front"
        raise cli.InputBlocked([Finding("release.aab_path", "missing", "no such file")])

    monkeypatch.setattr(cli, "load_input", blocked)
    assert stages() == 2
    assert stages.calls == []
    assert "INPUT BLOCKED release.aab_path" in capsys.readouterr().err


# --------------------------------------------------- the app stage's own rule

@pytest.fixture
def ensure(cfg, monkeypatch):
    """_ensure_app with the Google probe and the create subprocess stubbed.
    `exists` is replayed one answer per probe; an Exception is raised instead."""
    created = []

    def make(exists, create_code=0):
        seq = list(exists)

        def probe(_cfg, _pkg):
            answer = seq.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        def create(_env, inp):
            created.append(inp.app.package_name)
            return create_code, "4976214203258972759"   # (exit code, captured app id)

        monkeypatch.setattr(cli, "_app_exists", probe)
        monkeypatch.setattr(cli, "_create_shell", create)
        return lambda: cli._ensure_app(cfg, ".env", INPUT)

    make.created = created
    return make


def test_an_existing_app_is_never_recreated(ensure, capsys):
    assert ensure([True])() == 0
    assert ensure.created == []
    assert "already exists" in capsys.readouterr().err


def test_a_missing_app_is_created_then_reprobed(ensure, capsys):
    assert ensure([False, True])() == 0                  # missing, visible after create
    assert ensure.created == ["com.acme.habits"]
    assert "not found — creating it" in capsys.readouterr().err


def test_a_failed_create_stops_with_its_own_exit_code(ensure):
    assert ensure([False], create_code=4)() == 4         # 4 = local quota guard


def test_a_created_app_the_account_cannot_see_is_named_not_looped(ensure, capsys):
    assert ensure([False, False])() == 3
    assert "still cannot see it" in capsys.readouterr().err


def test_a_credential_failure_never_creates_an_app(ensure, capsys):
    from deploy.errors import CredentialError
    assert ensure([CredentialError("no key")])() == 3
    assert ensure.created == []
    assert "AUTH" in capsys.readouterr().err


# --------------------------------------------------- App content (steps 1-11)

def _content_input(**app_content):
    return PlayInput.model_validate({
        "app": {"package_name": "com.acme.habits", "name": "Habits", "category": "LIFESTYLE"},
        "concept": {"pitch": "A habit tracker."},
        "contact": {"email": "dev@acme.com", "website": "https://acme.com/support"},
        "urls": {"privacy_policy_url": "https://acme.com/privacy"},
        "release": {"version_codes": [1]},
        "app_content": app_content,
    })


def test_content_args_maps_the_input_to_playconsole_flags():
    s = " ".join(cli._content_args(_content_input(contains_ads=True,
                                                  target_age_bands=["16_17", "18_PLUS"])))
    assert "--privacy-policy https://acme.com/privacy" in s
    assert "--ads yes" in s                                  # contains_ads True
    assert "--category LIFESTYLE" in s
    assert "--contact-email dev@acme.com" in s and "--website https://acme.com/support" in s
    assert "--age-bands 16_17 18_PLUS" in s
    assert "--no-data-collection" in s                       # no csv, no collected facts
    assert all(f in s for f in ("--no-sign-in-required", "--no-financial-features",
                                "--no-health-features", "--not-government"))
    assert "--content-rating dev@acme.com" in s


def _with_aab(inp, path, manifest: bytes, **app_content):
    import zipfile
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("BundleConfig.pb", b"\x00")
        z.writestr("base/manifest/AndroidManifest.xml", manifest)
    return inp.model_copy(update={
        "release": inp.release.model_copy(update={"aab_path": str(path)}),
        "app_content": inp.app_content.model_copy(update=app_content)})


def test_advertising_id_no_is_sent_only_when_the_bundle_does_not_declare_it(tmp_path):
    without = _with_aab(_content_input(), tmp_path / "a.aab", b"\x00android.permission.INTERNET")
    assert "--no-advertising-id" in cli._content_args(without)
    with_ad_id = _with_aab(_content_input(), tmp_path / "b.aab",
                           b"\x00com.google.android.gms.permission.AD_ID")
    assert "--no-advertising-id" not in cli._content_args(with_ad_id)
    # No bundle and no answer: nothing is guessed.
    assert "--no-advertising-id" not in cli._content_args(_content_input())
    # An explicit answer wins over no bundle.
    assert "--no-advertising-id" in cli._content_args(_content_input(uses_advertising_id=False))


def _with_facts(collected: bool) -> PlayInput:
    return PlayInput.model_validate({
        "app": {"package_name": "com.acme.habits"}, "concept": {"pitch": "x"},
        "contact": {"email": "d@a.com"}, "release": {"version_codes": [1]},
        "data_safety": {"collected": [{"data_type": "Photos", "collected": collected,
                                       "shared": False, "purpose": ["App functionality"],
                                       "optional": False}]}})


def test_data_safety_no_is_sent_only_when_the_input_records_no_collection():
    """The 'No' declaration is answered by default, but never against the input's own
    record: data collected or shared means 'No' would be false."""
    assert "--no-data-collection" in cli._content_args(_with_facts(False))
    assert "--no-data-collection" not in cli._content_args(_with_facts(True))


def test_only_an_explicit_opt_in_switches_the_no_declaration_off():
    inp = PlayInput.model_validate({
        "app": {"package_name": "com.acme.habits"}, "concept": {"pitch": "x"},
        "contact": {"email": "d@a.com"}, "release": {"version_codes": [1]},
        "app_content": {"collects_user_data": True}})
    assert "--no-data-collection" not in " ".join(cli._content_args(inp))


def test_an_existing_app_with_an_app_id_gets_its_content_pushed(cfg, monkeypatch):
    pushed = {}
    monkeypatch.setattr(cli, "_app_exists", lambda _c, _p: True)
    monkeypatch.setattr(cli, "_push_content",
                        lambda env, app_id, inp: pushed.update(app_id=app_id) or 0)
    inp = _content_input()
    inp = inp.model_copy(update={"app": inp.app.model_copy(update={"app_id": "4976214203258972759"})})
    assert cli._ensure_app(cfg, ".env", inp) == 0
    assert pushed["app_id"] == "4976214203258972759"       # content pushed to the existing app


def test_an_existing_app_without_an_app_id_names_what_to_add(cfg, monkeypatch, capsys):
    """An app this flow never created and whose id the input does not carry: nothing
    to push to — say so, name the fix, do not fail the run."""
    monkeypatch.setattr(cli, "_app_exists", lambda _c, _p: True)
    monkeypatch.setattr(cli, "_push_content", lambda *a: (_ for _ in ()).throw(
        AssertionError("must not push without an app id")))
    assert cli._ensure_app(cfg, ".env", _content_input()) == 0
    err = capsys.readouterr().err
    assert "not created by this flow" in err and "app.app_id" in err   # names the exact fix


# ------------------------------------ the flow remembers the apps it creates (root fix)

def test_the_created_app_id_is_remembered_and_the_next_run_converges_on_it(cfg, monkeypatch):
    """Run 1 creates the shell and captures the id; run 2 finds the app existing and
    pushes App content to it with NO app_id in the input. Before this the id was
    captured and discarded, so an app the flow itself made was unreachable on the
    next run without hand-typing its id — the root of 'nothing gets pushed'."""
    from deploy.runstate import RunStateStore

    probes = iter([False, True])                         # run 1: missing, then visible
    monkeypatch.setattr(cli, "_app_exists", lambda _c, _p: next(probes))
    monkeypatch.setattr(cli, "_create_shell", lambda env, inp: (0, "4976214203258972759"))
    assert cli._ensure_app(cfg, ".env", _content_input()) == 0
    assert RunStateStore(cfg.db_path).app_id_for("com.acme.habits") == "4976214203258972759"

    pushed = {}
    monkeypatch.setattr(cli, "_app_exists", lambda _c, _p: True)   # run 2: it exists
    monkeypatch.setattr(cli, "_push_content",
                        lambda env, app_id, inp: pushed.update(app_id=app_id) or 0)
    assert cli._ensure_app(cfg, ".env", _content_input()) == 0    # input carries no app_id
    assert pushed["app_id"] == "4976214203258972759"


def test_a_create_that_exits_3_still_remembers_the_id(cfg, monkeypatch):
    """Exit 3 = the app EXISTS but its content did not finish. The id must be kept so
    the next run can finish it, instead of the app being orphaned."""
    from deploy.runstate import RunStateStore

    monkeypatch.setattr(cli, "_app_exists", lambda _c, _p: False)
    monkeypatch.setattr(cli, "_create_shell", lambda env, inp: (3, "4976214203258972759"))
    assert cli._ensure_app(cfg, ".env", _content_input()) == 3
    assert RunStateStore(cfg.db_path).app_id_for("com.acme.habits") == "4976214203258972759"


def test_an_input_app_id_wins_over_the_remembered_one(cfg, monkeypatch):
    from deploy.runstate import RunStateStore

    RunStateStore(cfg.db_path).remember_app_id("com.acme.habits", "111")
    pushed = {}
    monkeypatch.setattr(cli, "_app_exists", lambda _c, _p: True)
    monkeypatch.setattr(cli, "_push_content",
                        lambda env, app_id, inp: pushed.update(app_id=app_id) or 0)
    inp = _content_input()
    inp = inp.model_copy(update={"app": inp.app.model_copy(update={"app_id": "222"})})
    assert cli._ensure_app(cfg, ".env", inp) == 0
    assert pushed["app_id"] == "222"
