"""AI residue in the copy that ships: the em dash and its stand-ins, chatbot
phrasing, markdown Play shows literally, unfilled placeholders, stock LLM phrases
and emoji. Flagged as AI-generated in the repair loop (the model rewrites) and at
validate_spec (a hand-edited spec is refused), never silently edited."""
import pytest

from deploy.listing_text import check_ai_residue, fit_text_to_char_limit, parse_json
from deploy.manufacture import PLAY_CONTENT, build_user, validate_listing
from deploy.validate import ValidationHalt, validate_spec

from .test_manufacture import DESCRIPTION, GOOD, inp  # noqa: F401  (fixture)


@pytest.mark.parametrize("kind,text", [
    ("em dash", "Log breaks — and see them later."),
    ("em dash", "Timers—simple and fast."),
    ("spaced en dash", "Track focus – every day."),
    ("double hyphen", "Focus -- then rest."),
    ("spaced hyphen", "Focus Timer - Deep Work"),
    ("chatbot phrasing", "Certainly! Here is your updated listing."),
    ("chatbot phrasing", "As an AI language model I wrote this."),
    ("markdown", "**Fast** timers for work."),
    ("markdown", "Intro.\n# Features\n- one"),
    ("markdown", "Read [the guide](https://example.com)."),
    ("unfilled placeholder", "Welcome to [App Name]."),
    ("unfilled placeholder", "Add {feature} here."),
    ("unfilled placeholder", "Pricing: TODO"),
    ("stock LLM phrase", "Look no further for a timer."),
    ("stock LLM phrase", "Take your focus to the next level."),
    ("stock LLM phrase", "Whether you're a student or a writer, it works."),
    ("stock LLM phrase", "It's not just a timer, it's a habit."),
    ("emoji", "Stay focused 🚀"),
])
def test_each_kind_is_flagged_as_ai_generated(kind, text):
    f = check_ai_residue("listing.description", text)
    assert len(f) == 1 and f[0].code == "ai_generated"
    assert kind in f[0].message and "reads as AI-generated" in f[0].message


@pytest.mark.parametrize("text", [
    DESCRIPTION,                                          # "- " feature lines
    "A one-time purchase adds a built-in chart.",         # hyphens inside words
    "Pick 5–10 minute breaks.",                           # en dash as a range
    "A todo list with to-do reminders.",                  # the word, not the marker
    "Relay: Habit Tracker Streaks",
])
def test_ordinary_copy_is_clean(text):
    assert check_ai_residue("listing.description", text) == []


def test_title_emoji_is_left_to_title_rules_not_reported_twice():
    assert check_ai_residue("listing.title", "Relay 🚀 Habits") == []


def test_feedback_names_where_it_is_and_uses_no_dash_itself():
    msg = check_ai_residue("listing.description", "Log breaks — and see them.")[0].message
    assert '"Log breaks — and see them."' in msg
    assert check_ai_residue("f", msg.split(". Rewrite")[1]) == []


def test_scrub_keeps_the_em_dash_so_it_can_be_flagged():
    """Folding it to "-" only disguised it as "word - word"."""
    out = parse_json('{"description": "Log breaks \\u2014 and see them."}')
    assert out["description"] == "Log breaks — and see them."
    assert parse_json('{"t": "\\u201cquoted\\u201d"}')["t"] == '"quoted"'   # quotes still fold


def test_repair_loop_gets_the_finding(inp):
    _, findings = validate_listing({**GOOD, "shortDescription": GOOD["shortDescription"][:-1] + " — daily."}, inp)
    assert any(f.code == "ai_generated" and f.field == "listing.shortDescription" for f in findings)


def test_validate_spec_refuses_residue_in_what_ships(cfg, inp):
    from deploy.manufacture import manufacture
    from .test_manufacture import ScriptedLLM
    spec = manufacture(cfg, inp, client=ScriptedLLM(GOOD))
    edited = spec.model_copy(update={"listings": {"en-US": spec.listings["en-US"].model_copy(
        update={"full_description": DESCRIPTION + "\n\nBuilt for focus — nothing else."})}})
    with pytest.raises(ValidationHalt) as e:
        validate_spec(cfg, edited)
    assert [x.code for x in e.value.errors] == ["listing.ai_generated"]
    assert "listings.en-US.full_description" in e.value.errors[0].message


def test_trim_keeps_feature_lines_on_their_own_lines():
    out = fit_text_to_char_limit(DESCRIPTION + " " + "More history is kept. " * 200, 4000)
    assert out.startswith(DESCRIPTION) and check_ai_residue("d", out) == []


def test_prompt_states_the_rule_and_does_not_model_the_dash(inp):
    assert "NO AI RESIDUE" in PLAY_CONTENT
    for phrase in ("delve", "look no further", "to the next level", "a testament to", "embark on",
                   "harness the power", "in the realm of", "at your fingertips", "treasure trove",
                   "fast-paced world", "whether you're a"):
        assert phrase in PLAY_CONTENT, f"the prompt no longer names {phrase!r}"
        assert check_ai_residue("f", f"x {phrase} y"), f"prompt bans {phrase!r}, validator accepts it"
    dash_kinds = ("em dash", "spaced en dash", "double hyphen", "spaced hyphen", "markdown", "emoji")
    for text in (PLAY_CONTENT, build_user(inp, "en-US")):
        for f in check_ai_residue("prompt", text):
            found = f.message.split(". Rewrite")[0]          # the kinds, not the fixed advice
            assert not any(k in found for k in dash_kinds), found
