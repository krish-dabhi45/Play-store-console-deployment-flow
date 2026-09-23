"""Schema + validation tests. Regression tests from hardening (PRD §14) land here."""
import pytest
from pydantic import ValidationError

from deploy.executor.client import details_to_body, listing_to_body, release_to_body
from deploy.spec import AppDetails, DataSafety, Listing, Release
from deploy.validate import ValidationHalt, validate_spec

from .conftest import DETAILS, make_spec, real_screenshot



def _codes(cfg, spec):
    with pytest.raises(ValidationHalt) as e:
        validate_spec(cfg, spec)
    return {err.code for err in e.value.errors}


def test_valid_spec_passes(cfg, spec):
    validate_spec(cfg, spec)


@pytest.mark.parametrize("field,limit", [("title", 30), ("short_description", 80),
                                         ("full_description", 4000)])
def test_listing_length_limits(field, limit):
    base = {"locale": "en-US", "title": "t", "short_description": "s", "full_description": "f"}
    Listing(**{**base, field: "x" * limit})
    with pytest.raises(ValidationError):
        Listing(**{**base, field: "x" * (limit + 1)})


def test_release_notes_limit_500():
    Release(version_codes=[1], status="completed", release_notes={"en-US": "x" * 500})
    with pytest.raises(ValidationError):
        Release(version_codes=[1], status="completed", release_notes={"en-US": "x" * 501})


@pytest.mark.parametrize("kw", [
    {"status": "inProgress"},                        # staged needs a fraction
    {"status": "inProgress", "user_fraction": 1.0},  # exclusive upper bound
    {"status": "inProgress", "user_fraction": 0.0},  # exclusive lower bound
    {"status": "completed", "user_fraction": 0.5},   # full rollout carries no fraction
])
def test_rollout_rule_rejects(kw):
    with pytest.raises(ValidationError):
        Release(version_codes=[1], **kw)


def test_empty_version_codes_rejected():
    with pytest.raises(ValidationError):
        Release(version_codes=[], status="completed")


def test_contact_email_must_be_an_email():
    with pytest.raises(ValidationError):
        AppDetails(contact_email="not-an-email", default_language="en-US")


def test_image_count_caps(spec):
    with pytest.raises(ValidationError):
        make_spec(images={"en-US": {"icon": ["a.png", "b.png"]}})
    with pytest.raises(ValidationError):
        make_spec(images={"en-US": {"phoneScreenshots": ["x.png"] * 9}})


def test_listing_key_must_match_locale(spec):
    with pytest.raises(ValidationError):
        spec.model_validate({**spec.model_dump(), "listings": {"de-DE": spec.listings["en-US"].model_dump()}})


def test_default_language_needs_a_listing(cfg, spec):
    bad = spec.model_copy(update={"details": DETAILS.model_copy(update={"default_language": "de-DE"})})
    assert "listings.default_locale_missing" in _codes(cfg, bad)


def test_the_track_pin_catches_a_spec_aimed_elsewhere(cfg, spec):
    validate_spec(cfg, spec)  # unpinned: anything goes
    assert _codes(cfg.model_copy(update={"target_track": "beta"}), spec) == {"spec.track_mismatch"}


def test_release_notes_locale_needs_listing(cfg):
    assert "track.release.notes_unknown_locale" in _codes(cfg, make_spec(release_notes={"fr-FR": "Bonjour"}))


@pytest.mark.parametrize("title", ["Best Habit Tracker", "Habits #1 Tracker", "Free Habit Tracker",
                                   "Habit Tracker Sale"])
def test_title_promo_terms_rejected(cfg, title):
    assert "listing.title.promo_term" in _codes(cfg, make_spec(title=title))


def test_title_policy_has_no_substring_false_positives(cfg):
    validate_spec(cfg, make_spec(title="Stopwatch: Freestyle Laps"))  # "top", "free" inside words


def test_title_emoji_rejected(cfg):
    assert "listing.title.emoji" in _codes(cfg, make_spec(title="Habits \U0001F525"))


def test_local_files_must_exist_and_be_images(cfg, tmp_path):
    good, txt = tmp_path / "s.png", tmp_path / "s.txt"
    real_screenshot(good)
    txt.write_text("hi")
    validate_spec(cfg, make_spec(images={"en-US": {"phoneScreenshots": [str(good)]}}))
    codes = _codes(cfg, make_spec(aab_path=str(tmp_path / "nope.aab"),
                                  images={"en-US": {"phoneScreenshots": [str(txt), str(tmp_path / "x.png")]}}))
    assert codes == {"bundle.missing", "image.format", "image.missing"}


def test_data_safety_needs_header():
    with pytest.raises(ValidationError):
        DataSafety(safety_labels_csv="header only")


def test_api_bodies_use_discovery_field_names(spec):
    assert listing_to_body(spec.listings["en-US"]).keys() == {
        "language", "title", "shortDescription", "fullDescription"}
    assert details_to_body(spec.details).keys() == {
        "contactEmail", "contactWebsite", "contactPhone", "defaultLanguage"}
    body = release_to_body(spec.track.release)
    assert body["versionCodes"] == ["42"]          # int64 -> STRINGS
    assert "userFraction" not in body               # completed => no fraction
    assert body["releaseNotes"] == [{"language": "en-US", "text": "First internal build."}]
    assert "countryTargeting" not in body           # all_countries defaults off


def test_all_countries_only_targets_on_a_staged_rollout(spec):
    """Google accepts countryTargeting ONLY on a staged release (inProgress/halted) and
    rejects it on draft/completed ("Country targeting is only supported for staged
    releases" — observed live). So all_countries emits the field on a staged rollout
    and is a silent no-op (every country is the default) otherwise."""
    r = spec.track.release
    assert r.status == "completed"
    assert "countryTargeting" not in release_to_body(r.model_copy(update={"all_countries": True}))
    staged = r.model_copy(update={"all_countries": True, "status": "inProgress", "user_fraction": 0.1})
    assert release_to_body(staged)["countryTargeting"] == {"includeRestOfWorld": True}
    completed = r.model_copy(update={"all_countries": True, "status": "completed"})
    assert "countryTargeting" not in release_to_body(completed)


def test_a_release_name_is_sent_when_given_and_omitted_when_blank(spec):
    """The track release's name: sent as `name` when set (what shows on the internal
    track), omitted when "" so Google auto-names it '<versionName> (<code>)'."""
    assert "name" not in release_to_body(spec.track.release)              # default ""
    named = spec.track.release.model_copy(update={"name": "Internal 1 - first build"})
    assert release_to_body(named)["name"] == "Internal 1 - first build"


def test_a_release_name_change_re_plans_but_a_blank_name_never_does():
    from deploy.executor.plan import release_differs
    from deploy.spec import Release
    base = Release(version_codes=[1], status="draft", name="v1")
    assert release_differs(base, Release(version_codes=[1], status="draft", name="v2")) is True
    # desired "" means "let Google name it": it must not diff against a named observed
    assert release_differs(base, Release(version_codes=[1], status="draft", name="")) is False


def test_a_contact_phone_is_sent_in_the_form_google_stores_it():
    """Observed live: '+91 9825058754' is read back as '+919825058754'. Sending the
    spaced form made every re-run diff on contactPhone and re-patch details forever;
    canonicalizing at both boundaries makes a re-run a real no-op."""
    from deploy.spec import AppDetails, InputContact, canonical_phone

    assert canonical_phone("+91 9825058754") == "+919825058754"
    assert canonical_phone(" +1  555 0100 ") == "+15550100"
    assert canonical_phone("") == ""
    assert InputContact(email="a@b.co", phone="+91 9825058754").phone == "+919825058754"
    d = AppDetails(contact_email="a@b.co", contact_phone="+91 9825058754", default_language="en-US")
    assert details_to_body(d)["contactPhone"] == "+919825058754"


@pytest.mark.parametrize("title", [
    "Best Habit Tracker", "Top Habit Tracker", "#1 Habit Tracker", "Popular Habit Tracker",
    "New Habit Tracker", "Editor's Choice Habits", "Free Habit Tracker", "Habit Tracker Sale",
    "Habits 10% Off", "Habits Cash Back", "Habits Limited Time", "Habits App of the Year"])
def test_each_policy_term_is_rejected(title):
    from deploy.validate import title_rules
    assert [e.code for e in title_rules(title)] == ["listing.title.promo_term"]


def test_brand_word_is_exempt_from_the_policy_terms():
    from deploy.validate import title_rules
    assert title_rules("New York Transit: Subway Map", brand="New York Transit") == []
    assert [e.code for e in title_rules("New York Transit: Subway Map")] == ["listing.title.promo_term"]


def test_all_caps_and_repeated_specials_are_rejected_unless_the_name():
    from deploy.validate import title_rules
    assert [e.code for e in title_rules("HABIT TRACKER")] == ["listing.title.all_caps"]
    assert title_rules("NASA: Space Photos", brand="NASA") == []
    assert [e.code for e in title_rules("Habits!! Tracker")] == ["listing.title.repeated_special"]
    assert title_rules("C++ Tutor: Learn Code", brand="C++ Tutor") == []


def test_policy_terms_still_have_no_substring_false_positives():
    """The widened pattern must not fire inside a word: 'renew' is not 'new',
    'unpopular' is not 'popular', 'Newton' is not 'new'."""
    from deploy.validate import title_rules
    for title in ("Renew: Lease Reminders", "Newton: Physics Lab", "Topaz Photo Editor",
                  "Freestyle Lap Timer", "Discounted? Budget Notes"):
        assert title_rules(title) == [], title


def test_spec_gate_exempts_the_registered_name(cfg):
    """validate_spec passes app_name through, so a brand that looks like a promo
    term survives the final gate exactly as it survives the repair loop."""
    spec = make_spec(title="New York Transit: Map")
    assert "listing.title.promo_term" in _codes(cfg, spec)
    validate_spec(cfg, spec.model_copy(update={"app_name": "New York Transit"}))
