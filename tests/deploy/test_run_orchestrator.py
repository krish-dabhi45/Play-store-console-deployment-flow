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

INPUT = SimpleNamespace(app=SimpleNamespace(
    package_name="com.acme.habits", name="Habits", default_locale="en-US"))


@pytest.fixture
def stages(cfg, tmp_path, monkeypatch):
    """Replaces every stage with a recorder. Exit codes are set per test."""
    spec_out = tmp_path / "manufactured.json"
    spec_out.write_text("{}")
    calls, codes = [], {}

    monkeypatch.setattr(cli, "load_config", lambda env: cfg)
    monkeypatch.setattr(cli, "load_input", lambda path, c: INPUT)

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

    def blocked(path, c):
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
            return create_code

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
