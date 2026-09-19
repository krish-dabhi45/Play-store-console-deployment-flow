"""The `run` sequencing contract, with every stage stubbed.

test_e2e_flow.py drives `run` through the real stages; this file asserts the
runner's own rules in isolation: the order, that each stage's output reaches the
next, that the first non-zero exit stops everything after it, and that the
failing stage's code is what `run` returns.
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

    def create(env, inp):
        calls.append(("create", inp.app.package_name))
        return codes.get("create", 0)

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

    monkeypatch.setattr(cli, "_create_shell", create)
    monkeypatch.setattr(cli, "_manufacture", manufacture)
    monkeypatch.setattr(cli, "cmd_plan", plan)
    monkeypatch.setattr(cli, "cmd_deploy", deploy)

    def go(*argv, **stage_codes):
        codes.update(stage_codes)
        return cli.main(["run", "--input", "in.json", *argv])

    go.calls = calls
    go.spec_out = spec_out
    return go


def test_the_default_sequence_is_manufacture_plan_deploy(stages):
    assert stages("--yes") == 0
    assert [c[0] for c in stages.calls] == ["manufacture", "plan", "deploy"]


def test_create_is_opt_in_and_runs_first(stages):
    assert stages("--create", "--yes") == 0
    assert [c[0] for c in stages.calls] == ["create", "manufacture", "plan", "deploy"]
    assert stages.calls[0][1] == "com.acme.habits"   # fed from the input file


def test_plan_and_deploy_get_the_path_manufacture_wrote(stages):
    """The whole point of the runner: the spec deployed is the spec just built,
    not a same-named file left over from an earlier run."""
    assert stages("--yes") == 0
    by_stage = {c[0]: c for c in stages.calls}
    assert by_stage["plan"][1] == str(stages.spec_out)
    assert by_stage["deploy"][1] == str(stages.spec_out)


def test_yes_is_passed_through_to_deploy_only_when_given(stages):
    assert stages("--yes") == 0
    assert stages.calls[-1] == ("deploy", str(stages.spec_out), True)
    stages.calls.clear()
    assert stages() == 0
    assert stages.calls[-1] == ("deploy", str(stages.spec_out), False)


@pytest.mark.parametrize("failing,code,ran,skipped", [
    ("create", 4, ["create"], ["manufacture", "plan", "deploy"]),
    ("manufacture", 2, ["create", "manufacture"], ["plan", "deploy"]),
    ("plan", 3, ["create", "manufacture", "plan"], ["deploy"]),
    ("deploy", 4, ["create", "manufacture", "plan", "deploy"], []),
])
def test_the_first_non_zero_stops_the_sequence(stages, capsys, failing, code, ran, skipped):
    """No push-through: nothing after the failure runs, and the failing stage's
    own exit code is what the operator gets back."""
    assert stages("--create", "--yes", **{failing: code}) == code
    assert [c[0] for c in stages.calls] == ran

    err = capsys.readouterr().err
    assert f"({failing}), exit {code}" in err
    if skipped:
        assert f"did not run: {', '.join(skipped)}" in err
    else:
        assert "did not run:" not in err


def test_a_blocked_input_stops_before_the_irreversible_create(stages, monkeypatch, capsys):
    """The input is read once, up front — a create must never be spent on an
    input that manufacture was going to reject anyway."""
    from deploy.listing_text import Finding

    def blocked(path, c):
        raise cli.InputBlocked([Finding("release.aab_path", "missing", "no such file")])

    monkeypatch.setattr(cli, "load_input", blocked)      # overrides the stages fixture
    assert stages("--create") == 2
    assert stages.calls == []
    assert "INPUT BLOCKED release.aab_path" in capsys.readouterr().err


def test_run_is_reported_in_stage_order_with_a_final_ok(stages, capsys):
    assert stages("--yes") == 0
    err = capsys.readouterr().err
    assert err.index("[1/3] manufacture") < err.index("[2/3] plan") < err.index("[3/3] deploy")
    assert "3/3 stages OK" in err
