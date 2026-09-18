"""Manufacture end-to-end on the repair loop + JSON parser in
deploy/listing_text.py, with a scripted LLM in place of NVIDIA. Every prompt
and every rejection fed back to the model is asserted — no network, no key."""
import json
from pathlib import Path

import pytest

from deploy.config import DeployConfig
from deploy.manufacture import (PLAY_CONTENT, ManufactureError, build_llm_client, build_user,
                                manufacture)
from deploy.spec import PlayInput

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
    aab.write_bytes(b"aab")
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
    assert (spec.details.contact_email, spec.details.contact_website, spec.details.default_language) == (
        "mittalvagadiyaios@gmail.com", "https://beetonz.com/apps/relay/support", "en-US")
    assert (spec.track.track, spec.track.release.version_codes, spec.track.release.status) == (
        "internal", [1], "draft")
    assert spec.track.release.release_notes == {}      # first release: no notes
    assert spec.aab_path == inp.release.aab_path
    assert spec.data_safety.safety_labels_csv.splitlines()[1] == (
        "Other user-generated content,TRUE,FALSE,App functionality,FALSE")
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


def test_non_json_answer_is_repaired(cfg, inp):
    llm = ScriptedLLM("Sure! Here is your listing.", GOOD)
    manufacture(cfg, inp, client=llm)
    assert "not valid JSON" in llm.calls[1]["feedback"]


def test_exhausted_repair_halts_with_no_spec(cfg, inp):
    bad = {**GOOD, "title": "x"}
    with pytest.raises(ManufactureError, match=r"\[en-US\] repair loop exhausted"):
        manufacture(cfg, inp, client=ScriptedLLM(bad, bad, bad))


def test_one_call_per_locale_each_in_its_language(cfg, inp):
    multi = inp.model_copy(update={"app": inp.app.model_copy(update={"locales": ["de-DE"]})})
    llm = ScriptedLLM(GOOD, GOOD)
    spec = manufacture(cfg, multi, client=llm)
    assert sorted(spec.listings) == ["de-DE", "en-US"]
    assert sorted(c["user"].splitlines()[0] for c in llm.calls) == [
        "Locale: de-DE - write every field in this locale's language.",
        "Locale: en-US - write every field in this locale's language."]


@pytest.mark.parametrize("kw,msg", [({"nvidia_model": "m"}, "NVIDIA_API_KEY is empty"),
                                    ({"nvidia_api_key": "k", "nvidia_model": "Your_Model_Here"},
                                     "NVIDIA_MODEL is not set")])
def test_client_refuses_missing_key_or_placeholder_model(kw, msg):
    with pytest.raises(ManufactureError, match=msg):
        build_llm_client(DeployConfig(**kw))
