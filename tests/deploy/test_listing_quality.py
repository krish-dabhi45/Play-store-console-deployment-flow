"""The repair loop's Play-listing rules beyond length and AI residue: generic
claims, rank claims, the description repeating the short description (Play store
listing guidance, answer/13393723), lines not traceable to the input, the title's
search words not reinforced (answer/4448378), and "No Ads" as a title deal term."""
import pytest

from deploy.listing_text import strip_markdown
from deploy.manufacture import validate_listing
from deploy.validate import title_rules

from .test_manufacture import DESCRIPTION, GOOD, inp  # noqa: F401  (fixture)


def _codes(data, inp, locale=None):
    return {f.code for f in validate_listing(data, inp, locale)[1]}


def test_the_good_listing_passes_every_rule(inp):
    assert validate_listing(GOOD, inp)[1] == []


@pytest.mark.parametrize("short", [
    "An easy to use habit tracker that keeps streaks through skipped days.",
    "Habit tracker with streaks: stay organized and see every missed day.",
    "Track habits and streaks every day. Download now and see missed days.",
])
def test_generic_claims_are_rejected(inp, short):
    assert "generic_copy" in _codes({**GOOD, "shortDescription": short}, inp)


@pytest.mark.parametrize("line", [
    "The #1 habit tracker for streaks.", "The best streak tracker ever made.",
    "An award-winning habit tracker.", "Loved by millions of users every day.",
])
def test_rank_claims_in_the_description_are_rejected(inp, line):
    assert "deceptive_claim" in _codes({**GOOD, "description": DESCRIPTION + "\n\n" + line}, inp)


def test_longest_streak_is_not_a_rank_claim(inp):
    d = DESCRIPTION + "\n\nYour longest streak and best week stay on the habit's detail screen."
    assert "deceptive_claim" not in _codes({**GOOD, "description": d}, inp)


def test_description_must_not_repeat_the_short_description(inp):
    d = GOOD["shortDescription"] + "\n\n" + DESCRIPTION
    assert "repeats_short_description" in _codes({**GOOD, "description": d}, inp)


def test_feature_line_with_nothing_from_the_input_is_rejected(inp):
    d = DESCRIPTION.replace("- A home screen widget lists what is still due.",
                            "- A beautiful modern design you will love.")
    findings = validate_listing({**GOOD, "description": d}, inp)[1]
    bad = [f for f in findings if f.code == "not_from_input"]
    assert len(bad) == 1 and "beautiful modern design" in bad[0].message


def test_title_search_words_must_recur_in_the_short_description(inp):
    short = "Mark each day done or skipped and see the date every one was missed."
    findings = validate_listing({**GOOD, "shortDescription": short}, inp)[1]
    assert [f.field for f in findings if f.code == "search_term_missing"] == ["listing.shortDescription"]


def test_word_matching_checks_skip_non_english_locales(inp):
    """root() and the stopword list are English: a German listing is not held to them."""
    d = DESCRIPTION.replace("- A home screen widget lists what is still due.",
                            "- A beautiful modern design you will love.")
    assert "not_from_input" not in _codes({**GOOD, "description": d}, inp, "de-DE")


def test_markdown_is_removed_without_changing_a_word():
    text = "**Streaks** that survive skips.\n# Features\n* Tap to mark done\nSee `CSV` [export](https://x.io)."
    assert strip_markdown(text) == ("Streaks that survive skips.\nFeatures\n- Tap to mark done\n"
                                    "See CSV export (https://x.io).")


def test_markdown_from_the_model_never_reaches_the_listing(inp):
    data, findings = validate_listing({**GOOD, "title": "**Relay: Habit Tracker Streaks**"}, inp)
    assert data["title"] == "Relay: Habit Tracker Streaks"
    assert "ai_generated" not in {f.code for f in findings}


def test_no_ads_is_a_title_deal_term():
    """answer/13393723: "Words like 'Free' and 'No Ads' promote deals.\""""
    assert [e.code for e in title_rules("Relay No Ads Habit Tracker")] == ["listing.title.promo_term"]
