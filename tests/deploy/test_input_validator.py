"""Front gate: every check runs before any LLM call, and every finding is reported."""
import json
import struct
from pathlib import Path

import pytest

from deploy.config import DeployConfig
from deploy.errors import InputBlocked
from deploy.artifacts import image_info
from deploy.input_validator import load_input, validate_input

from .conftest import real_aab

EXAMPLE = Path(__file__).parents[2] / "examples" / "relay-habit-tracker.play.json"


def png(w, h, colour=2, depth=8):
    ihdr = struct.pack(">IIBBBBB", w, h, depth, colour, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\0\0\0\0"


def jpeg(w, h):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\1\1\0\0\1\0\1\0\0"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\1\x11\0"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


@pytest.fixture
def raw(tmp_path):
    aab = tmp_path / "app-release.aab"
    real_aab(aab)
    r = json.loads(EXAMPLE.read_text())
    r["release"]["aab_path"] = str(aab)
    return r


def blocked(raw, cfg=None) -> dict[str, str]:
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, cfg or DeployConfig())
    return {f.code: f.field for f in e.value.findings}


def test_valid_example_passes(raw):
    assert validate_input(raw, DeployConfig()).app.package_name == "bz.relay.app"


def test_schema_error_is_a_finding_not_a_traceback(raw):
    raw["app"]["unknown"] = "x"
    assert blocked(raw) == {"schema": "app.unknown"}


def test_missing_file_and_bad_json_are_findings(tmp_path):
    with pytest.raises(InputBlocked, match="does not exist"):
        load_input(str(tmp_path / "nope.json"), DeployConfig())
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    with pytest.raises(InputBlocked) as e:
        load_input(str(bad), DeployConfig())
    assert e.value.findings[0].code == "not_json"


def test_in_progress_without_fraction_is_blocked(raw):
    raw["release"]["status"] = "inProgress"
    assert blocked(raw) == {"release.rollout": "release.user_fraction"}


def test_the_track_pin_is_checked(raw):
    assert blocked(raw, DeployConfig(target_track="beta")) == {"spec.track_mismatch": "release.track"}


def test_the_package_name_comes_only_from_the_input(raw):
    """No environment pin can contradict app.package_name."""
    assert "package_name" not in DeployConfig.model_fields
    assert validate_input(raw, DeployConfig()).app.package_name == raw["app"]["package_name"]


def test_icon_must_be_512_rgba_png(raw, tmp_path):
    good, small, rgb = tmp_path / "i.png", tmp_path / "s.png", tmp_path / "r.png"
    good.write_bytes(png(512, 512, colour=6))
    small.write_bytes(png(256, 256, colour=6))
    rgb.write_bytes(png(512, 512, colour=2))
    raw["media"]["icon"] = str(good)
    validate_input(raw, DeployConfig())
    raw["media"]["icon"] = str(small)
    assert blocked(raw) == {"image.dimensions": "media.icon"}
    raw["media"]["icon"] = str(rgb)
    assert blocked(raw) == {"image.color": "media.icon"}


def test_icon_over_1024_kb_is_blocked(raw, tmp_path):
    fat = tmp_path / "fat.png"
    fat.write_bytes(png(512, 512, colour=6) + b"\0" * (1024 * 1024))
    raw["media"]["icon"] = str(fat)
    assert blocked(raw) == {"image.too_large": "media.icon"}


def test_screenshot_with_alpha_is_blocked(raw, tmp_path):
    shot = tmp_path / "s.png"
    shot.write_bytes(png(1080, 1920, colour=6))
    raw["media"]["phoneScreenshots"] = [str(shot)]
    assert blocked(raw) == {"image.color": "media.phoneScreenshots"}


def test_screenshot_sides_and_jpeg_size_are_read(raw, tmp_path):
    ok, tiny = tmp_path / "ok.jpg", tmp_path / "tiny.jpg"
    ok.write_bytes(jpeg(1080, 1920))
    tiny.write_bytes(jpeg(200, 400))
    assert image_info(ok.read_bytes()) == ("jpeg", 1080, 1920, None, None)
    raw["media"]["phoneScreenshots"] = [str(ok)]
    validate_input(raw, DeployConfig())
    raw["media"]["phoneScreenshots"] = [str(tiny)]
    assert blocked(raw) == {"image.dimensions": "media.phoneScreenshots"}


def test_tablet_screenshots_have_their_own_floor(raw, tmp_path):
    """1080 px per side for 7"/10", against 320 for phone — a phone-sized file
    passes the phone rule and must still fail the tablet one."""
    shot = tmp_path / "t.jpg"
    shot.write_bytes(jpeg(720, 1280))
    raw["media"]["phoneScreenshots"] = [str(shot)]
    validate_input(raw, DeployConfig())
    raw["media"]["phoneScreenshots"] = []
    raw["media"]["sevenInchScreenshots"] = [str(shot)]
    assert blocked(raw) == {"image.dimensions": "media.sevenInchScreenshots"}


def test_feature_graphic_must_be_1024x500(raw, tmp_path):
    fg = tmp_path / "fg.jpg"
    fg.write_bytes(jpeg(1024, 512))
    raw["media"]["featureGraphic"] = str(fg)
    assert blocked(raw) == {"image.dimensions": "media.featureGraphic"}


def test_too_many_screenshots_are_blocked(raw, tmp_path):
    shot = tmp_path / "s.jpg"
    shot.write_bytes(jpeg(1080, 1920))
    raw["media"]["phoneScreenshots"] = [str(shot)] * 9
    assert blocked(raw) == {"image.count": "media.phoneScreenshots"}


def test_every_finding_is_reported_not_just_the_first(raw, tmp_path):
    raw["release"]["aab_path"] = "build/nope.aab"
    raw["release"]["status"] = "inProgress"
    raw["media"]["icon"] = str(tmp_path / "missing.png")
    txt = tmp_path / "shot.png"
    txt.write_text("not an image")
    raw["media"]["phoneScreenshots"] = [str(txt)]
    assert set(blocked(raw)) == {"bundle.missing", "release.rollout", "image.missing", "image.format"}


# ------------------------------------------------------------------ Data Safety CSV

HEADER = ('Question ID (machine readable),Response (machine readable),Response value,'
          'Answer requirement,Human-friendly question label')
ROW = 'DATA_COLLECTED_UGC,RESPONSE_YES,Yes,Required,Does your app collect user content?'


def csv_file(tmp_path, text, name="ds.csv"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_no_csv_path_is_fine(raw):
    """No csv_path never BLOCKS: a listing-only run for an app whose Data safety is
    not ready yet must stay legal. (Whether it warns depends on `collected` — see the
    data-safety-gap tests below.)"""
    assert raw["data_safety"].get("csv_path") is None
    validate_input(raw, DeployConfig())


def test_a_well_formed_export_passes(raw, tmp_path):
    raw["data_safety"]["csv_path"] = csv_file(tmp_path, f"{HEADER}\n{ROW}\n")
    validate_input(raw, DeployConfig())


def test_a_missing_csv_is_a_finding(raw, tmp_path):
    raw["data_safety"]["csv_path"] = str(tmp_path / "nope.csv")
    assert blocked(raw) == {"csv.missing": "data_safety.csv_path"}


@pytest.mark.parametrize("text,code", [
    ("", "csv.empty"),
    (f"{HEADER}\n", "csv.no_answers"),
    (f"{HEADER}\n,,,,\n", "csv.no_answers"),
    ("Some,Other,Columns\nvalue,x,y\n", "csv.columns"),
    ("Question ID (machine readable),Response value\nX,Yes\n", "csv.columns"),
])
def test_a_malformed_export_is_named_precisely(raw, tmp_path, text, code):
    raw["data_safety"]["csv_path"] = csv_file(tmp_path, text)
    assert blocked(raw) == {code: "data_safety.csv_path"}


def test_a_console_export_with_a_utf8_bom_still_loads(raw, tmp_path):
    """Play Console exports the CSV with a BOM; reading it as plain UTF-8 would
    make the first column name '\\ufeffQuestion ID (machine readable)' and fail."""
    p = tmp_path / "bom.csv"
    p.write_bytes(b"\xef\xbb\xbf" + f"{HEADER}\n{ROW}\n".encode())
    raw["data_safety"]["csv_path"] = str(p)
    validate_input(raw, DeployConfig())


def test_a_non_utf8_file_is_a_finding(raw, tmp_path):
    p = tmp_path / "latin.csv"
    p.write_bytes(b"\xff\xfe\x00bad binary")
    raw["data_safety"]["csv_path"] = str(p)
    assert blocked(raw) == {"csv.encoding": "data_safety.csv_path"}


# ------------------------------------------------- the Data safety gap (warn, never block)

def test_the_default_data_safety_is_no_and_never_warns(raw, capsys):
    """Data safety defaults to answering the form 'No' (sent by the app stage), so an
    input that records no collected or shared data has nothing unset or to warn about."""
    from deploy.input_validator import data_safety_gap

    raw["app_content"] = {"contains_ads": True}
    raw["data_safety"] = {"collected": [{"data_type": "Approximate location", "collected": False,
                                         "shared": False, "purpose": ["App functionality"],
                                         "optional": False}]}
    inp = validate_input(raw, DeployConfig(), full_run=True)
    assert "LEFT UNSET" not in capsys.readouterr().err
    assert data_safety_gap(inp) is None


def test_no_data_declaration_against_recorded_collection_is_blocked(raw):
    """2026-09-24, com.kerf.cutlist: the input recorded crash logs as collected, and
    the run declared 'collects and shares no user data' to Google anyway."""
    raw["app_content"] = {"contains_ads": True}
    raw["data_safety"] = {"collected": [{"data_type": "Crash logs", "collected": True,
                                         "shared": False, "purpose": ["App functionality"],
                                         "optional": True}]}
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, DeployConfig(), full_run=True)
    f = next(f for f in e.value.findings if f.code == "data_safety.contradicts_collected")
    assert f.field == "app_content.collects_user_data" and "'Crash logs'" in f.message
    validate_input(raw, DeployConfig())                  # a listing-only run sends no declaration
    raw["app_content"] = {"contains_ads": True, "collects_user_data": True}
    validate_input(raw, DeployConfig(), full_run=True)   # opted in: left for the console, not blocked


def test_opting_into_collected_data_without_a_csv_warns_up_front_but_never_blocks(raw, capsys):
    """collects_user_data: true switches the default 'No' off, and the real answers
    need the console export. Opted in with no csv_path used to be silent and showed
    up as a blank form after an 11-minute run; now it is said at validation, before
    manufacture — as a note, so the run still proceeds."""
    from deploy.input_validator import data_safety_gap

    raw["app_content"] = {"collects_user_data": True}
    inp = validate_input(raw, DeployConfig())                      # no InputBlocked
    err = capsys.readouterr().err
    assert "LEFT UNSET" in err and "Export to CSV" in err and "data_safety.csv_path" in err
    assert data_safety_gap(inp) is not None


def test_the_data_safety_note_goes_away_once_a_csv_is_given(raw, tmp_path, capsys):
    raw["app_content"] = {"collects_user_data": True}
    raw["data_safety"]["csv_path"] = csv_file(tmp_path, f"{HEADER}\n{ROW}\n")
    validate_input(raw, DeployConfig())
    assert "LEFT UNSET" not in capsys.readouterr().err


def test_schema_errors_and_value_errors_are_reported_in_one_pass(raw, tmp_path):
    """One Validate must report EVERY problem. A schema error (bad package, bad email)
    used to raise before the rollout / bundle / image checks ran, so the operator fixed
    two errors, validated again, and only then saw the next ones."""
    raw["app"]["package_name"] = "not a package"
    raw["contact"]["email"] = "no-at-sign"
    raw["release"]["status"] = "draft"
    raw["release"]["user_fraction"] = 0.5            # fraction on a draft: rollout rule
    raw["media"]["phoneScreenshots"] = [str(tmp_path / "missing.png")]
    got = blocked(raw)
    assert got["schema"] in ("app.package_name", "contact.email")
    assert {"release.rollout", "image.missing"} <= set(got)
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, DeployConfig())
    fields = [f.field for f in e.value.findings]
    assert {"app.package_name", "contact.email", "release.user_fraction",
            "media.phoneScreenshots"} <= set(fields)
    assert len(fields) == len(set((f.field, f.code) for f in e.value.findings))   # no duplicates


def test_pattern_errors_are_explained_not_shown_as_regex(raw):
    raw["app"]["package_name"] = "not a package"
    raw["contact"]["email"] = "no-at-sign"
    del raw["concept"]["pitch"]
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, DeployConfig())
    msgs = {f.field: f.message for f in e.value.findings}
    assert msgs["app.package_name"].startswith("must look like com.company.app")
    assert msgs["contact.email"].startswith("must be an email address")
    assert msgs["concept.pitch"] == "is required"
    assert not any("^" in m or "pattern" in m for m in msgs.values())   # no raw regex leaks
    raw["concept"]["pitch"] = ""                       # an emptied form field arrives as ""
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, DeployConfig())
    assert {f.field: f.message for f in e.value.findings}["concept.pitch"] == "is required"


# --------------------------------------------- App content a full run requires

def _aab_with_manifest(path, manifest: bytes) -> str:
    import zipfile
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("BundleConfig.pb", b"\x00placeholder")
        z.writestr("base/manifest/AndroidManifest.xml", manifest)
    return str(path)


_AD_ID = b"\x12\x27com.google.android.gms.permission.AD_ID"


def test_a_full_run_requires_a_privacy_policy_but_manufacture_does_not(raw):
    raw["urls"]["privacy_policy_url"] = ""
    assert validate_input(raw, DeployConfig())                  # listing-only stays legal
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, DeployConfig(), full_run=True)
    assert {f.code: f.field for f in e.value.findings} == {"privacy.missing": "urls.privacy_policy_url"}


def test_a_full_run_requires_the_ads_answer_and_never_assumes_one(raw):
    """contains_ads defaulted to True, so an app without ads was declared to Google
    as showing ads unless the input said otherwise."""
    del raw["app_content"]["contains_ads"]
    assert validate_input(raw, DeployConfig())                  # listing-only stays legal
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, DeployConfig(), full_run=True)
    assert {f.code: f.field for f in e.value.findings} == {"ads.missing": "app_content.contains_ads"}
    raw["app_content"]["contains_ads"] = False
    assert validate_input(raw, DeployConfig(), full_run=True).app_content.contains_ads is False


def test_a_full_run_refuses_a_privacy_policy_that_is_not_a_url(raw):
    raw["urls"]["privacy_policy_url"] = "relay.app/privacy"
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, DeployConfig(), full_run=True)
    assert {f.code for f in e.value.findings} == {"privacy.not_a_url"}


def test_the_missing_privacy_policy_is_reported_with_the_schema_errors(raw):
    """One validation reports every problem: a schema error must not hide it."""
    raw["urls"]["privacy_policy_url"] = ""
    raw["app"]["unknown"] = "x"
    with pytest.raises(InputBlocked) as e:
        validate_input(raw, DeployConfig(), full_run=True)
    assert {f.code for f in e.value.findings} == {"schema", "privacy.missing"}


def test_advertising_id_is_read_from_the_bundle(tmp_path, raw):
    from deploy.input_validator import advertising_id_use
    raw["release"]["aab_path"] = _aab_with_manifest(tmp_path / "no.aab", b"\x00android.permission.INTERNET")
    assert advertising_id_use(validate_input(raw, DeployConfig())) is False
    raw["release"]["aab_path"] = _aab_with_manifest(tmp_path / "yes.aab", _AD_ID)
    assert advertising_id_use(validate_input(raw, DeployConfig())) is True
    raw["release"]["aab_path"] = None
    assert advertising_id_use(validate_input(raw, DeployConfig())) is None


def test_declaring_no_advertising_id_against_a_bundle_that_has_it_is_blocked(tmp_path, raw):
    raw["release"]["aab_path"] = _aab_with_manifest(tmp_path / "yes.aab", _AD_ID)
    raw["app_content"] = {**(raw.get("app_content") or {}), "uses_advertising_id": False}
    assert blocked(raw) == {"ad_id.contradicts_bundle": "app_content.uses_advertising_id"}
