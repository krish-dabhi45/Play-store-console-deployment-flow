"""Manufacture end-to-end on the repair loop + JSON parser in
deploy/listing_text.py, with a scripted LLM in place of NVIDIA. Every prompt
and every rejection fed back to the model is asserted — no network, no key."""
import json
from pathlib import Path

import pytest

from deploy.config import DeployConfig
from deploy.errors import PipelineHalt
from deploy.manufacture import PLAY_CONTENT, build_llm_client, build_user, manufacture
from deploy.spec import PlayInput

from .conftest import real_aab

EXAMPLE = Path(__file__).parents[2] / "examples" / "relay-habit-tracker.play.json"

DESCRIPTION = (
    "Relay tracks habits by the days they apply to and tells you exactly what happened on "
    "every date: done, skipped with a reason, or missed.\n\n"
    "- The today screen lists only the habits due today.\n"
    "- Tap to mark a habit done, swipe to skip it and pick a reason.\n"
    "- A skip keeps your streak; a missed day resets it, and the detail screen shows which "
    "happened on which date.\n"
    "- Current streak, longest streak and completion rate over 30 and 90 days per habit.\n"
    "- Reminders at a set time or on arriving at a saved location.\n"
    "- A home screen widget lists what is still due.\n"
    "- Pause a habit for a date range so a holiday leaves no gap in its history.\n"
    "- Pro removes the three habit limit and adds the year view, location reminders and CSV export.\n\n"
    "For people who keep habits on some days of the week and want an honest record of each one."
)
GOOD = {"title": "Relay: Habit Tracker Streaks",
        "shortDescription": "Mark habits done, keep streaks through skips, and see every missed day.",
        "description": DESCRIPTION, "whatsNew": ""}


class ScriptedLLM:
    """Implements listing_text.LLMClient; replays answers in order."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    async def generate(self, system_prompt, user_prompt, repair_feedback=None, temperature=None):
        self.calls.append({"system": system_prompt, "user": user_prompt, "feedback": repair_feedback})
        a = self.answers.pop(0)
        return a if isinstance(a, str) else json.dumps(a)


@pytest.fixture
def inp(tmp_path):
    aab = tmp_path / "app-release.aab"
    real_aab(aab)
    raw = json.loads(EXAMPLE.read_text())
    raw["release"]["aab_path"] = str(aab)   # validate_spec checks the build exists
    return PlayInput.model_validate(raw)


@pytest.fixture
def cfg():
    return DeployConfig(llm_max_attempts=3)


def test_example_input_manufactures_full_spec(cfg, inp):
    llm = ScriptedLLM(GOOD)
    spec = manufacture(cfg, inp, client=llm)

    # LLM prose, exactly as answered (after listing_text.scrub), newlines intact
    listing = spec.listings["en-US"]
    assert (listing.title, listing.short_description) == (GOOD["title"], GOOD["shortDescription"])
    assert listing.full_description == DESCRIPTION
    assert listing.full_description.count("\n- ") == 8
    # everything else copied from the input file, never generated
    assert spec.package_name == "bz.relay.app"
    # copied from the input verbatim (the passthrough contract), not a drift-prone literal
    assert (spec.details.contact_email, spec.details.contact_website, spec.details.default_language) == (
        inp.contact.email, inp.contact.website, inp.app.default_locale)
    assert (spec.track.track, spec.track.release.version_codes, spec.track.release.status) == (
        "internal", [1], "draft")
    assert spec.track.release.release_notes == {}      # first release: no notes
    assert spec.aab_path == inp.release.aab_path
    assert spec.data_safety is None                     # until the Console CSV template is mapped
    assert len(llm.calls) == 1 and llm.calls[0]["system"] == PLAY_CONTENT


def test_prompt_carries_only_input_facts(inp):
    user = build_user(inp, "en-US")
    assert user.startswith("Locale: en-US")
    assert inp.concept.pitch in user
    assert "Features:" not in user and "Audience:" not in user   # empty in the input => omitted
    assert "leave whatsNew empty" in user


def test_repair_loop_feeds_back_exact_violations_then_accepts(cfg, inp):
    bad = {**GOOD, "title": "Best Relay Habit Tracker For Streaks",  # 36 chars + promo term
           "shortDescription": "A seamless way to keep streaks going through skips and misses."}
    llm = ScriptedLLM(bad, GOOD)
    spec = manufacture(cfg, inp, client=llm)

    assert spec.listings["en-US"].title == GOOD["title"]
    fb = llm.calls[1]["feedback"]
    assert "listing.title" in fb and "30" in fb                  # length, field named
    assert "'Best'" in fb                                         # Play promo-term rule
    assert "seamless" in fb                                       # banned-filler rule (listing_text.check_banned_words)


def test_invented_release_notes_are_rejected(cfg, inp):
    llm = ScriptedLLM({**GOOD, "whatsNew": "- Faster sync"}, GOOD)
    manufacture(cfg, inp, client=llm)
    assert "no changelog was supplied" in llm.calls[1]["feedback"]


def test_changelog_requires_release_notes(cfg, inp):
    upd = inp.model_copy(update={"concept": inp.concept.model_copy(update={"changelog": ["added widget"]})})
    llm = ScriptedLLM(GOOD, {**GOOD, "whatsNew": "- Added a home screen widget."})
    spec = manufacture(cfg, upd, client=llm)
    assert "whatsNew is required" in llm.calls[1]["feedback"]
    assert spec.track.release.release_notes == {"en-US": "- Added a home screen widget."}


def test_overlong_prose_is_trimmed_at_a_sentence_not_failed(cfg, inp):
    long_desc = DESCRIPTION + "\n\n" + " ".join(["Each habit keeps its own history."] * 130)
    spec = manufacture(cfg, inp, client=ScriptedLLM({**GOOD, "description": long_desc}))
    d = spec.listings["en-US"].full_description
    assert len(d) <= 4000 and d.endswith(".")
    # the trim keeps each "- " feature on its own line, not run into one paragraph
    assert d.startswith(DESCRIPTION)


def test_non_json_answer_is_repaired(cfg, inp):
    llm = ScriptedLLM("Sure! Here is your listing.", GOOD)
    manufacture(cfg, inp, client=llm)
    assert "not valid JSON" in llm.calls[1]["feedback"]


def test_exhausted_repair_halts_with_no_spec(cfg, inp):
    bad = {**GOOD, "title": "x"}
    with pytest.raises(PipelineHalt, match=r"listing\[en-US\]: "):
        manufacture(cfg, inp, client=ScriptedLLM(bad, bad, bad))


def test_one_call_per_locale_each_in_its_language(cfg, inp):
    multi = inp.model_copy(update={"app": inp.app.model_copy(update={"locales": ["de-DE"]})})
    llm = ScriptedLLM(GOOD, GOOD)
    spec = manufacture(cfg, multi, client=llm)
    assert sorted(spec.listings) == ["de-DE", "en-US"]
    assert sorted(c["user"].splitlines()[0] for c in llm.calls) == [
        "Locale: de-DE. Write every field in this locale's language.",
        "Locale: en-US. Write every field in this locale's language."]


@pytest.mark.parametrize("kw,msg", [({"nvidia_model": "m"}, "NVIDIA_API_KEY is empty"),
                                    ({"nvidia_api_key": "k", "nvidia_model": "Your_Model_Here"},
                                     "NVIDIA_MODEL is not set")])
def test_client_refuses_missing_key_or_placeholder_model(kw, msg):
    with pytest.raises(PipelineHalt, match=msg):
        build_llm_client(DeployConfig(**kw))


# ------------------------------------------------------------------ registered app name

def test_prompt_carries_the_registered_name(inp):
    named = inp.model_copy(update={"app": inp.app.model_copy(update={"name": "Relay"})})
    lines = build_user(named, "en-US").splitlines()
    assert lines[1] == ("The app's registered name is 'Relay'. The title must contain it; "
                        "add the strongest search term a user would actually type.")


def test_empty_name_keeps_the_prompt_unchanged(inp):
    assert build_user(inp, "en-US").splitlines()[1].startswith("App pitch: ")


def test_title_without_the_registered_name_regenerates(cfg, inp):
    named = inp.model_copy(update={"app": inp.app.model_copy(update={"name": "Relay"})})
    llm = ScriptedLLM({**GOOD, "title": "Habit Tracker: Streaks & Skips"}, GOOD)
    spec = manufacture(cfg, named, client=llm)
    assert "must contain the app's registered name 'Relay'" in llm.calls[1]["feedback"]
    assert spec.app_name == "Relay"


def test_a_brand_that_looks_like_a_promo_term_survives_the_loop(cfg, inp):
    """The exemption reaches the repair loop, not just validate_spec: a title that
    IS the registered name must be accepted on the first call, with no feedback."""
    named = inp.model_copy(update={"app": inp.app.model_copy(update={"name": "New Leaf"})})
    llm = ScriptedLLM({**GOOD, "title": "New Leaf: Habit Tracker"})
    spec = manufacture(cfg, named, client=llm)
    assert len(llm.calls) == 1
    assert spec.listings["en-US"].title == "New Leaf: Habit Tracker"


# ------------------------------------------------------------------ trim + floor

def test_trimmed_short_description_under_floor_regenerates(cfg, inp):
    short = "Tick a habit done or skip it with a reason today. Streaks survive skips but not misses."
    llm = ScriptedLLM({**GOOD, "shortDescription": short}, GOOD)
    manufacture(cfg, inp, client=llm)
    fb = llm.calls[1]["feedback"]
    assert "listing.shortDescription: 87 chars was over the 80 cap" in fb
    assert "left only 49, under the 60 minimum" in fb


def test_a_trim_that_stays_above_the_floor_is_still_accepted(cfg, inp):
    """Only a trim that lands UNDER the floor is a finding; trimming is the
    deterministic fix for an overlong field, not a failure in itself."""
    long_desc = DESCRIPTION + " " + " ".join(["Each habit keeps its own history."] * 130)
    llm = ScriptedLLM({**GOOD, "description": long_desc})
    spec = manufacture(cfg, inp, client=llm)
    assert len(llm.calls) == 1
    assert 700 <= len(spec.listings["en-US"].full_description) <= 4000


# ------------------------------------------------------------------ one halt for every node

def test_two_failing_locales_are_both_named_in_one_halt(cfg, inp):
    multi = inp.model_copy(update={"app": inp.app.model_copy(update={"locales": ["de-DE"]})})
    bad = {**GOOD, "title": "x"}
    with pytest.raises(PipelineHalt) as e:
        manufacture(DeployConfig(llm_max_attempts=1), multi, client=ScriptedLLM(bad, bad))
    assert [r.split(":")[0] for r in e.value.reasons] == ["listing[en-US]", "listing[de-DE]"]


def test_second_gate_errors_join_the_same_halt(inp):
    pinned = DeployConfig(llm_max_attempts=1, target_track="production")
    with pytest.raises(PipelineHalt) as e:
        manufacture(pinned, inp, client=ScriptedLLM(GOOD))
    assert e.value.stage == "manufacture"
    assert e.value.reasons[0].startswith("spec.track_mismatch: ")


# ------------------------------------------------------------------ CLI

class CountingClient(ScriptedLLM):
    async def aclose(self):
        pass


def _cli_input(tmp_path, inp) -> str:
    path = tmp_path / "in.json"
    path.write_text(inp.model_dump_json())
    return str(path)


def test_cli_blocks_a_missing_aab_with_zero_llm_calls(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    llm = CountingClient()
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: llm)
    bad = inp.model_copy(update={"release": inp.release.model_copy(update={"aab_path": "build/nope.aab"})})
    code = cli.main(["manufacture", "--input", _cli_input(tmp_path, bad)])
    assert code == 2 and llm.calls == []
    assert "INPUT BLOCKED release.aab_path: 'build/nope.aab' does not exist" in capsys.readouterr().err


def test_cli_stores_spec_under_output_by_package_and_version(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: CountingClient(GOOD))
    monkeypatch.setattr("deploy.manufacture.OUTPUT_DIR", tmp_path / "output")
    assert cli.main(["manufacture", "--input", _cli_input(tmp_path, inp)]) == 0
    out = tmp_path / "output" / "bz.relay.app-1.json"
    assert capsys.readouterr().out.strip() == str(out)
    assert json.loads(out.read_text())["listings"]["en-US"]["title"] == GOOD["title"]


def test_cli_explicit_out_wins_over_the_default(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: CountingClient(GOOD))
    monkeypatch.setattr("deploy.manufacture.OUTPUT_DIR", tmp_path / "output")
    out = tmp_path / "elsewhere" / "spec.json"
    assert cli.main(["manufacture", "--input", _cli_input(tmp_path, inp), "--out", str(out)]) == 0
    assert out.is_file() and not (tmp_path / "output").exists()


def test_content_command_prints_listing_and_spend(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: CountingClient(GOOD))
    assert cli.main(["content", "--input", _cli_input(tmp_path, inp)]) == 0
    out = capsys.readouterr().out
    assert json.loads(out[:out.index("\n\n")])["title"] == GOOD["title"]
    assert f"           title  {len(GOOD['title']):>5}   20-30" in out


def test_content_command_rejects_a_locale_the_input_does_not_carry(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    llm = CountingClient(GOOD)
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: llm)
    code = cli.main(["content", "--input", _cli_input(tmp_path, inp), "--locale", "fr-FR"])
    assert code == 2 and llm.calls == []
    assert "INPUT BLOCKED locale: 'fr-FR' is not one of ['en-US']" in capsys.readouterr().err


def test_content_command_halts_on_an_exhausted_repair_loop(tmp_path, inp, monkeypatch, capsys):
    import deploy.cli as cli
    bad = {**GOOD, "title": "x"}
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig(llm_max_attempts=1))
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: CountingClient(bad))
    assert cli.main(["content", "--input", _cli_input(tmp_path, inp)]) == 2
    assert "MANUFACTURE HALT: listing[en-US]: " in capsys.readouterr().err


# ------------------------------------------------------------------ Data Safety passthrough

DS_CSV = ("Question ID (machine readable),Response (machine readable),Response value,"
          "Answer requirement,Human-friendly question label\n"
          'DATA_COLLECTED_UGC,RESPONSE_YES,Yes,Required,"Does your app collect, or share, UGC?"\n')


def test_the_operator_csv_is_shipped_byte_for_byte(cfg, inp, tmp_path):
    """Google's importer reads question ids this repo cannot produce or correct,
    so the export is passed through unchanged — no re-encoding, no re-quoting."""
    p = tmp_path / "ds.csv"
    p.write_text(DS_CSV, encoding="utf-8")
    with_csv = inp.model_copy(update={
        "data_safety": inp.data_safety.model_copy(update={"csv_path": str(p)})})
    spec = manufacture(cfg, with_csv, client=ScriptedLLM(GOOD))
    assert spec.data_safety.safety_labels_csv == DS_CSV


def test_no_csv_means_the_spec_carries_none(cfg, inp):
    spec = manufacture(cfg, inp, client=ScriptedLLM(GOOD))
    assert spec.data_safety is None
