"""deploy/aggregator.py — merge the LLM's per-locale prose with the input-file
facts into one DeploymentSpec. The prose is faked here (the aggregator never calls
the LLM); everything else is copied from the input verbatim."""
import json
from pathlib import Path

from deploy.aggregator import aggregate
from deploy.spec import PlayInput

EXAMPLE = Path(__file__).parents[2] / "examples" / "focus-timer.no-aab.play.json"

PROSE = {"en-US": {
    "title": "Focus Timer: Pomodoro",
    "shortDescription": "Time Pomodoro work and breaks, and log focused minutes daily.",
    "description": "A Pomodoro timer that logs focused minutes. " * 15,
    "whatsNew": "",
}}


def _inp(**overrides):
    raw = json.loads(EXAMPLE.read_text())
    raw.update(overrides)
    return PlayInput.model_validate(raw)


def test_aggregate_merges_prose_and_input_facts():
    spec = aggregate(_inp(), PROSE)
    assert spec.listings["en-US"].title == "Focus Timer: Pomodoro"
    assert spec.listings["en-US"].short_description.startswith("Time Pomodoro")
    assert spec.package_name == _inp().app.package_name
    assert spec.app_name == "Focus Timer"
    assert spec.aab_path is None
    assert spec.track.track == "internal" and spec.track.release.status == "draft"
    assert spec.track.release.version_codes == [1]
    assert spec.details.contact_email == _inp().contact.email
    assert spec.data_safety is None                     # example carries no csv_path


def test_aggregate_omits_release_notes_when_the_prose_has_none():
    assert aggregate(_inp(), PROSE).track.release.release_notes == {}   # whatsNew is ""


def test_aggregate_fills_data_safety_from_a_template(tmp_path):
    tmpl = tmp_path / "ds.csv"
    tmpl.write_text(
        "Question ID (machine readable),Response (machine readable),Response value,"
        "Answer requirement,Human-friendly question label\n"
        "DS_COLLECTS,,,Required,Does your app collect data?\n")
    inp = _inp(data_safety={"csv_path": str(tmpl), "answers": {"DS_COLLECTS": "No"}})
    spec = aggregate(inp, PROSE)
    assert spec.data_safety is not None
    assert "DS_COLLECTS,,No,Required" in spec.data_safety.safety_labels_csv
