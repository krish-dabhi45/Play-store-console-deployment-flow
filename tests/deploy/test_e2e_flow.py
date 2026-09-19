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

from .conftest import FakeSvc, http_error
from .test_manufacture import EXAMPLE, GOOD, CountingClient

FRESH = {"edits.details.get": {}, "edits.listings.list": {"listings": []},
         "edits.bundles.list": {"bundles": []}, "edits.images.list": {"images": []},
         "edits.tracks.get": http_error(404)}


@pytest.fixture
def flow(tmp_path, monkeypatch):
    """Wires both outside systems and hands back a runner for the real CLI."""
    import deploy.cli as cli

    aab = tmp_path / "app-release.aab"
    aab.write_bytes(b"not a real bundle")
    raw = json.loads(EXAMPLE.read_text())
    raw["release"]["aab_path"] = str(aab)
    raw["app"]["name"] = "Relay"
    inp = tmp_path / "play_input.json"
    inp.write_text(json.dumps(raw))

    cfg = DeployConfig(service_account_json="sa.json", db_path=str(tmp_path / "runs.db"),
                       backoff_cap_s=0, max_retries=3, require_approval=True)
    monkeypatch.setattr(cli, "load_config", lambda env: cfg)
    monkeypatch.setattr("deploy.manufacture.OUTPUT_DIR", tmp_path / "output")

    class Flow:
        input_path = str(inp)
        config = cfg
        out = tmp_path / "output" / "bz.relay.app-1.json"

        llm = None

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
    for stage in ("manufacture", "plan", "deploy"):
        assert stage in out.err
    assert "3/3 stages OK" in out.err


def test_run_stops_at_the_first_failing_stage(flow, capsys):
    """plan cannot reach the app, so deploy must never be attempted."""
    svc = flow.against(FakeSvc({"edits.insert": http_error(404)}))
    assert flow.run(TITLED, "--yes") == 3                       # plan's own exit code

    err = capsys.readouterr().err
    assert "HALTED at stage 2/3 (plan)" in err
    assert "did not run: deploy" in err
    assert "edits.commit" not in svc.paths()


def test_run_prints_the_ledger_reason_when_deploy_halts(flow, capsys):
    """The deploy stage halts on a Google data rejection: `run` names the reason
    and the run id rather than leaving the operator to derive one."""
    svc = flow.against(FakeSvc({**FRESH,
                               "edits.validate": http_error(400, "title too long", field="title")}))
    assert flow.run(TITLED, "--yes") == 2

    err = capsys.readouterr().err
    assert "HALTED at stage 3/3 (deploy)" in err
    assert "why it halted (from the ledger):" in err
    assert "DATA_REJECTED" in err and "title too long" in err
    assert "status --run-id" in err
    assert "edits.commit" not in svc.paths()


def test_run_plan_only_never_commits(flow, capsys):
    svc = flow.against(FakeSvc(dict(FRESH)))
    assert flow.run(TITLED, "--plan-only") == 0

    assert "2/2 stages OK" in capsys.readouterr().err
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
