"""The prompt is code: its numbers, banned words and policy terms must be the
validator's, or a live run halts on a rule the model was never shown."""
import re

from deploy.listing_text import check_banned_words, check_deceptive_claims, check_generic_copy
from deploy.manufacture import (FULL_DESCRIPTION_MAX, FULL_DESCRIPTION_MIN, PLAY_CONTENT,
                                SHORT_DESCRIPTION_MAX, SHORT_DESCRIPTION_MIN, TITLE_MAX,
                                TITLE_MIN)
from deploy.validate import title_rules


def _range(prompt: str, label: str) -> tuple[int, int]:
    m = re.search(rf"(?<![\w`]){label}:[^\n]*?(\d+)-(\d+)", prompt)
    assert m, f"{label}: the prompt states no range"
    return int(m.group(1)), int(m.group(2))


def test_prompt_asks_for_every_field_assemble_ships():
    for field in ("title", "shortDescription", "description", "whatsNew"):
        assert f'"{field}"' in PLAY_CONTENT, f"{field} is missing from the output schema"


def test_prompt_ranges_sit_inside_the_validator_ranges():
    for label, floor, cap in (("title", TITLE_MIN, TITLE_MAX),
                              ("shortDescription", SHORT_DESCRIPTION_MIN, SHORT_DESCRIPTION_MAX),
                              ("description", FULL_DESCRIPTION_MIN, FULL_DESCRIPTION_MAX)):
        low, high = _range(PLAY_CONTENT, label)
        assert floor <= low <= high <= cap, f"{label}: prompt {low}-{high}, validator {floor}-{cap}"


def test_every_banned_word_in_the_prompt_is_banned_by_the_validator():
    line = re.search(r"Banned words:([^\n.]*)", PLAY_CONTENT)
    assert line, "the prompt no longer lists the banned words"
    for word in (w.strip(" .") for w in line.group(1).split(",")):
        assert check_banned_words("f", f"a {word} thing"), f"prompt bans {word!r}, validator accepts it"


def test_every_title_policy_term_in_the_prompt_is_rejected_by_title_rules():
    line = re.search(r"promotional term \(([^)]*)\)", PLAY_CONTENT)
    assert line, "the prompt no longer lists the title policy terms"
    for term in (t.strip() for t in line.group(1).split(",")):
        assert any(e.code == "listing.title.promo_term" for e in title_rules(f"Relay {term} Tracker")), \
            f"prompt bans {term!r} in the title, title_rules accepts it"


def test_release_notes_cap_in_the_prompt_is_the_schema_cap():
    """whatsNew has no floor, only Play's 500-char cap — Release._notes_limit
    rejects anything longer, so the prompt must state that same number."""
    from deploy.spec import RELEASE_NOTES_MAX
    assert f"at most {RELEASE_NOTES_MAX} characters" in PLAY_CONTENT


def test_prompt_states_the_caps_and_the_validator_enforces_them():
    """The prompt's own caps are Play Console's published limits, so a listing the
    model writes to the prompt cannot overflow the pydantic Listing model."""
    from deploy.spec import (FULL_DESCRIPTION_MAX as SPEC_FULL,
                             SHORT_DESCRIPTION_MAX as SPEC_SHORT, TITLE_MAX as SPEC_TITLE)
    assert (TITLE_MAX, SHORT_DESCRIPTION_MAX, FULL_DESCRIPTION_MAX) == (
        SPEC_TITLE, SPEC_SHORT, SPEC_FULL)


def _listed(prompt: str, heading: str) -> list[str]:
    m = re.search(rf"{heading}:?([^\n]*)", prompt)
    assert m, f"the prompt no longer lists {heading!r}"
    return [t.strip(" .") for t in m.group(1).split(":")[-1].split(",") if t.strip(" .")]


def test_every_generic_phrase_in_the_prompt_is_rejected():
    for phrase in _listed(PLAY_CONTENT, "Generic phrases, true of any app"):
        if phrase.startswith("Name the"):
            continue
        assert check_generic_copy("f", f"It is {phrase} here."), f"prompt bans {phrase!r}, validator accepts it"


def test_every_rank_claim_in_the_prompt_is_rejected():
    for claim in _listed(PLAY_CONTENT, "No rank or superiority claim"):
        assert check_deceptive_claims("f", f"The {claim} habit app."), f"prompt bans {claim!r}, validator accepts it"
