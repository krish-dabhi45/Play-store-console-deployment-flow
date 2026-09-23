"""End to end: input file -> manufacture -> stored spec -> plan -> deploy -> commit.

Every stage is the real one, driven through the real CLI entry points: the front
gate, the repair loop, spec assembly, the local validation gate, the plan diff,
the apply sequence and the runstate store. Only the two outside systems are
substituted — the LLM by a scripted client, androidpublisher by FakeSvc — so what
this asserts is that the bytes manufacture produces are the bytes the executor
sends to Google.
"""
import json
from pathlib import Path

import pytest

from deploy.config import DeployConfig
from deploy.executor import apply
from deploy.runstate import RunStateStore, make_run_id, spec_hash
from deploy.spec import DeploymentSpec

from .conftest import FakeSvc, http_error, real_aab
from .test_manufacture import EXAMPLE, GOOD, CountingClient

FRESH = {"edits.details.get": {}, "edits.listings.list": {"listings": []},
         "edits.bundles.list": {"bundles": []}, "edits.images.list": {"images": []},
         "edits.tracks.get": http_error(404)}


@pytest.fixture
def flow(tmp_path, monkeypatch):
    """Wires both outside systems and hands back a runner for the real CLI."""
    import deploy.cli as cli

    aab = tmp_path / "app-release.aab"
    real_aab(aab)
    raw = json.loads(EXAMPLE.read_text())
    raw["release"]["aab_path"] = str(aab)
    raw["app"]["name"] = "Relay"
    inp = tmp_path / "play_input.json"
    inp.write_text(json.dumps(raw))
    pkg = raw["app"]["package_name"]          # follow the example, not a hardcoded name

    cfg = DeployConfig(service_account_json="sa.json", db_path=str(tmp_path / "runs.db"),
                       backoff_cap_s=0, max_retries=3, require_approval=True)
    monkeypatch.setattr(cli, "load_config", lambda env: cfg)
    monkeypatch.setattr("deploy.manufacture.OUTPUT_DIR", tmp_path / "output")

    # The app stage shells out to `python -m playconsole`, which drives a real
    # Chrome and creates a REAL app. Stubbed here so the run stays offline; the
    # stub records the package and returns whatever the test asks for.
    create_calls, create_code = [], {"v": 0}

    def fake_create(env, inp_):
        create_calls.append(inp_.app.package_name)
        return create_code["v"], "4976214203258972759"   # (exit code, captured app id)

    monkeypatch.setattr(cli, "_create_shell", fake_create)
    # An input with app.app_id (the example has a real one) takes the existing-app
    # path, which pushes App content through the same playconsole subprocess.
    push_calls = []
    monkeypatch.setattr(cli, "_push_content",
                        lambda env, app_id, inp_: push_calls.append(app_id) or 0)

    class Flow:
        input_path = str(inp)
        config = cfg
        package = pkg
        out = tmp_path / "output" / f"{pkg}-1.json"
        creates = create_calls

        llm = None

        def create_returns(self, code):
            """Make the stubbed app-shell create fail (4 = local quota guard)."""
            create_code["v"] = code

        def manufacture(self, *answers):
            self.llm = CountingClient(*answers)
            monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda c: self.llm)
            return cli.main(["manufacture", "--input", self.input_path])

        def against(self, svc):
            monkeypatch.setattr(apply, "make_client", lambda _: svc)
            monkeypatch.setattr("deploy.executor.auth.make_client", lambda _: svc)
            monkeypatch.setattr(cli, "get_state", __import__(
                "deploy.executor.state", fromlist=["get_state"]).get_state)
            return svc

        def plan(self):
            return cli.main(["plan", "--spec", str(self.out)])

        def deploy(self, yes=True):
            return cli.main(["deploy", "--spec", str(self.out)] + (["--yes"] if yes else []))

        def run(self, answer, *argv):
            """The orchestrator, driven exactly as an operator would drive it."""
            self.llm = CountingClient(answer)
            monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda c: self.llm)
            return cli.main(["run", "--input", self.input_path, *argv])

    return Flow()


TITLED = {**GOOD, "title": "Relay: Habit Tracker"}


def test_full_chain_input_to_committed(flow, capsys):
    assert flow.manufacture(TITLED) == 0
    capsys.readouterr()

    spec = DeploymentSpec.model_validate_json(flow.out.read_text())
    assert spec.app_name == "Relay"
    assert spec.listings["en-US"].title == TITLED["title"]
    assert spec.data_safety is None

    svc = flow.against(FakeSvc(dict(FRESH)))
    assert flow.plan() == 0
    planned = [ln.split()[0] for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert planned == ["upload_bundle", "set_details", "set_listing", "set_track", "commit"]
    assert "edits.delete" in svc.paths()            # plan is read-only: its edit is dropped

    svc = flow.against(FakeSvc(dict(FRESH)))
    assert flow.deploy() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "committed"

    p = svc.paths()
    assert p[-2:] == ["edits.validate", "edits.commit"]
    # manufacture left Data Safety unset, so nothing is posted to the endpoint
    # whose placeholder CSV Google rejects.
    assert "applications.dataSafety" not in p


def test_the_bytes_google_receives_are_the_bytes_manufacture_wrote(flow, capsys):
    assert flow.manufacture(TITLED) == 0
    spec = DeploymentSpec.model_validate_json(flow.out.read_text())

    sent = {}

    def record(name):
        def handler(kw):
            sent[name] = kw
            return {}
        return handler

    svc = flow.against(FakeSvc({**FRESH,
                               "edits.listings.update": record("listing"),
                               "edits.details.patch": record("details"),
                               "edits.tracks.update": record("track")}))
    assert flow.deploy() == 0
    capsys.readouterr()

    assert sent["listing"]["body"] == {
        "language": "en-US",
        "title": spec.listings["en-US"].title,
        "shortDescription": spec.listings["en-US"].short_description,
        "fullDescription": spec.listings["en-US"].full_description,
    }
    assert sent["details"]["body"]["contactEmail"] == spec.details.contact_email
    assert sent["track"]["body"] == {
        "track": "internal",
        "releases": [{"versionCodes": ["1"], "status": "draft"}],
    }


def test_a_bad_input_never_reaches_the_llm_or_google(flow, capsys):
    """The front gate is the whole point of costing nothing for a bad input: the
    scripted client is wired in and must still record zero calls."""
    raw = json.loads(Path(flow.input_path).read_text())
    raw["release"]["aab_path"] = "build/nope.aab"
    Path(flow.input_path).write_text(json.dumps(raw))

    assert flow.manufacture(TITLED) == 2
    assert flow.llm.calls == []
    assert not flow.out.exists()
    assert "INPUT BLOCKED release.aab_path" in capsys.readouterr().err


def test_rerunning_the_same_spec_is_a_noop_not_a_second_publish(flow, capsys):
    assert flow.manufacture(TITLED) == 0
    svc = flow.against(FakeSvc(dict(FRESH)))
    assert flow.deploy() == 0
    n = len(svc.paths())
    assert flow.deploy() == 0
    assert len(svc.paths()) == n
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["status"] == "committed"


def test_a_production_spec_without_approval_publishes_nothing(flow, capsys, monkeypatch):
    assert flow.manufacture(TITLED) == 0
    spec = DeploymentSpec.model_validate_json(flow.out.read_text())
    prod = spec.model_copy(update={"track": spec.track.model_copy(update={"track": "production"})})
    flow.out.write_text(prod.model_dump_json())

    svc = flow.against(FakeSvc(dict(FRESH)))
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert flow.deploy(yes=False) == 4
    p = svc.paths()
    assert "edits.commit" not in p
    assert not any(x.split(".")[-1] in ("update", "patch", "upload") for x in p)
    assert "declined" in capsys.readouterr().err


def test_a_google_data_rejection_halts_and_lands_in_the_ledger(flow, capsys):
    assert flow.manufacture(TITLED) == 0
    spec = DeploymentSpec.model_validate_json(flow.out.read_text())
    svc = flow.against(FakeSvc({**FRESH,
                               "edits.validate": http_error(400, "title too long", field="title")}))
    assert flow.deploy() == 2
    assert "DATA_REJECTED" in capsys.readouterr().err
    assert "edits.commit" not in svc.paths() and "edits.delete" in svc.paths()

    run_id = make_run_id(spec.package_name, spec_hash(spec.model_dump_json()), spec.track.track)
    store = RunStateStore(flow.config.db_path)
    entries = store.ledger_for_run(run_id)
    assert len(entries) == 1 and entries[0].field == "title"
    assert store.result(run_id) == "halted"


# ------------------------------------------------------------- the one command


def test_run_does_input_to_committed_in_one_command(flow, capsys):
    """What used to be three commands and three exit codes read by hand."""
    svc = flow.against(FakeSvc(dict(FRESH)))
    assert flow.run(TITLED, "--yes") == 0

    out = capsys.readouterr()
    assert flow.out.exists()                                   # manufacture wrote the spec
    assert svc.paths()[-2:] == ["edits.validate", "edits.commit"]
    for stage in ("manufacture", "app", "plan", "deploy"):
        assert stage in out.err
    assert "4/4 stages OK" in out.err
    assert flow.creates == []                    # the app already existed: no create spent


def test_run_creates_the_missing_app_then_carries_on_to_commit(flow, capsys):
    """The default flow, first deploy of a brand-new package: Google 404s the
    probe, the shell is created, and the SAME run goes on to commit — no second
    command, no flag."""
    seen = {"n": 0}

    def insert(_kw):
        seen["n"] += 1
        if seen["n"] == 1:
            raise http_error(404)                # probe: app does not exist yet
        return {"id": f"edit{seen['n']}"}        # after the create, it does

    svc = flow.against(FakeSvc({**FRESH, "edits.insert": insert}))
    assert flow.run(TITLED, "--yes") == 0

    err = capsys.readouterr().err
    assert "not found — creating it" in err
    assert flow.creates == [flow.package]        # created once, for the input's package
    assert "4/4 stages OK" in err
    assert svc.paths()[-2:] == ["edits.validate", "edits.commit"]


def test_run_stops_at_the_app_stage_when_the_shell_cannot_be_created(flow, capsys):
    """The app is missing and the create refuses (4 = local quota guard), so
    nothing after it runs and the create's own exit code comes back."""
    svc = flow.against(FakeSvc({**FRESH, "edits.insert": http_error(404)}))
    flow.create_returns(4)
    assert flow.run(TITLED, "--yes") == 4

    err = capsys.readouterr().err
    assert "HALTED at stage 2/4 (app)" in err
    assert "did not run: plan, deploy" in err
    assert "edits.commit" not in svc.paths()


def test_run_prints_the_ledger_reason_when_deploy_halts(flow, capsys):
    """The deploy stage halts on a Google data rejection: `run` names the reason
    and the run id rather than leaving the operator to derive one."""
    svc = flow.against(FakeSvc({**FRESH,
                               "edits.validate": http_error(400, "title too long", field="title")}))
    assert flow.run(TITLED, "--yes") == 2

    err = capsys.readouterr().err
    assert "HALTED at stage 4/4 (deploy)" in err
    assert "why it halted (from the ledger):" in err
    assert "DATA_REJECTED" in err and "title too long" in err
    assert "status --run-id" in err
    assert "edits.commit" not in svc.paths()


def test_run_plan_only_never_commits(flow, capsys):
    svc = flow.against(FakeSvc(dict(FRESH)))
    assert flow.run(TITLED, "--plan-only") == 0

    assert "3/3 stages OK" in capsys.readouterr().err
    assert "edits.commit" not in svc.paths()
    assert not any(x.split(".")[-1] in ("update", "patch", "upload") for x in svc.paths())


def test_run_halts_on_a_bad_input_before_spending_anything(flow, capsys):
    raw = json.loads(Path(flow.input_path).read_text())
    raw["release"]["aab_path"] = "build/nope.aab"
    Path(flow.input_path).write_text(json.dumps(raw))

    svc = flow.against(FakeSvc(dict(FRESH)))
    assert flow.run(TITLED, "--yes") == 2
    assert flow.llm.calls == []          # no LLM call
    assert svc.paths() == []             # no Google call
    assert not flow.out.exists()
    assert "INPUT BLOCKED release.aab_path" in capsys.readouterr().err
