"""Schema + validation tests. Regression tests from hardening (PRD §14) land here."""
import pytest
from pydantic import ValidationError

from deploy.executor.client import details_to_body, listing_to_body, release_to_body
from deploy.manufacture import render_data_safety_csv
from deploy.spec import AppDetails, DataCollectionFact, DataSafety, Listing, Release
from deploy.validate import ValidationHalt, validate_spec

from .conftest import DETAILS, make_spec

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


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


def test_config_pins_catch_wrong_app_or_track(cfg, spec):
    validate_spec(cfg, spec)  # unpinned: anything goes
    pinned = cfg.model_copy(update={"package_name": "com.other.app", "target_track": "beta"})
    assert _codes(pinned, spec) == {"spec.package_mismatch", "spec.track_mismatch"}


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
    good.write_bytes(PNG)
    txt.write_text("hi")
    validate_spec(cfg, make_spec(images={"en-US": {"phoneScreenshots": [str(good)]}}))
    codes = _codes(cfg, make_spec(aab_path=str(tmp_path / "nope.aab"),
                                  images={"en-US": {"phoneScreenshots": [str(txt), str(tmp_path / "x.png")]}}))
    assert codes == {"bundle.missing", "image.format", "image.missing"}


def test_data_safety_needs_header():
    with pytest.raises(ValidationError):
        DataSafety(safety_labels_csv="header only")


def test_data_safety_csv_is_verbatim_facts():
    facts = [DataCollectionFact(data_type="Email, address", collected=True, shared=True,
                                purpose=["Account", "Analytics"], optional=True)]
    assert render_data_safety_csv(facts) == ('data_type,collected,shared,purpose,optional\n'
                                             '"Email, address",TRUE,TRUE,Account|Analytics,TRUE\n')


def test_api_bodies_use_discovery_field_names(spec):
    assert listing_to_body(spec.listings["en-US"]).keys() == {
        "language", "title", "shortDescription", "fullDescription"}
    assert details_to_body(spec.details).keys() == {
        "contactEmail", "contactWebsite", "contactPhone", "defaultLanguage"}
    body = release_to_body(spec.track.release)
    assert body["versionCodes"] == ["42"]          # int64 -> STRINGS
    assert "userFraction" not in body               # completed => no fraction
    assert body["releaseNotes"] == [{"language": "en-US", "text": "First internal build."}]
