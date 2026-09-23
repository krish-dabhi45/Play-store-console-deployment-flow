"""Two defects, both reproduced before the fix:

  * any file renamed .aab passed — a 43-byte text file was accepted as the app
    bundle, and the mistake surfaced only after a full upload to Google.
  * the front gate read an image's IHDR while validate_spec checked the first
    eight bytes, so a spec that skipped the front gate shipped bad images.
    deploy/artifacts.py is now the one definition and both gates call it.
"""
import zipfile

import pytest

from deploy.artifacts import bundle_findings, image_findings
from deploy.config import DeployConfig
from deploy.spec import AppDetails, DeploymentSpec, Listing, Release, TrackSpec
from deploy.validate import ValidationHalt, validate_spec

from .conftest import real_aab, real_icon, real_png, real_screenshot


def _codes(findings):
    return {f.code for f in findings}


def test_a_real_bundle_and_real_images_pass(tmp_path):
    assert bundle_findings(real_aab(tmp_path / "a.aab")) == []
    assert image_findings("icon", real_icon(tmp_path / "i.png")) == []
    assert image_findings("featureGraphic", real_png(tmp_path / "f.png", 1024, 500)) == []
    assert image_findings("phoneScreenshots", real_screenshot(tmp_path / "s.png")) == []


def test_a_text_file_renamed_aab_is_rejected(tmp_path):
    p = tmp_path / "app-release.aab"
    p.write_text("I am a text file, not an Android App Bundle")
    assert _codes(bundle_findings(str(p))) == {"bundle.not_a_bundle"}


def test_an_apk_is_named_as_an_apk(tmp_path):
    """Uploading an APK to the bundle endpoint needs a different fix than
    'this is not a zip', so it gets its own code."""
    p = tmp_path / "app-release.aab"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00")
        z.writestr("classes.dex", b"dex\n035\x00")
    assert _codes(bundle_findings(str(p))) == {"bundle.is_an_apk"}


@pytest.mark.parametrize("build,code", [
    (lambda z: z.writestr("readme.txt", b"just a zip"), "bundle.not_a_bundle"),
    (lambda z: (z.writestr("BundleConfig.pb", b"\x00"),
                z.writestr("feature/manifest/AndroidManifest.xml", b"\x00")), "bundle.no_base_module"),
])
def test_a_zip_that_is_not_a_bundle_is_named(tmp_path, build, code):
    p = tmp_path / "app.aab"
    with zipfile.ZipFile(p, "w") as z:
        build(z)
    assert _codes(bundle_findings(str(p))) == {code}


def test_png_magic_bytes_alone_are_not_an_image(tmp_path):
    """The old validate_spec check: eight bytes and nothing else."""
    p = tmp_path / "icon.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    assert _codes(image_findings("icon", str(p))) == {"image.format"}


def _spec(**kw):
    return DeploymentSpec(
        package_name="com.example.app",
        details=AppDetails(contact_email="a@b.com", default_language="en-US"),
        listings={"en-US": Listing(locale="en-US", title="Example: A Real App",
                                   short_description="A short description that spends its budget.",
                                   full_description="A full description of what this app does.")},
        track=TrackSpec(track="internal", release=Release(version_codes=[1], status="draft")), **kw)


def test_both_gates_now_reach_the_same_verdict(tmp_path):
    """The parity that was missing: identical files, identical answer."""
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    aab = tmp_path / "app.aab"
    aab.write_text("not a bundle")
    with pytest.raises(ValidationHalt) as e:
        validate_spec(DeployConfig(), _spec(aab_path=str(aab),
                                            images={"en-US": {"icon": [str(icon)]}}))
    assert {err.code for err in e.value.errors} == {"image.format", "bundle.not_a_bundle"}


def test_validate_spec_accepts_real_artifacts(tmp_path):
    validate_spec(DeployConfig(), _spec(
        aab_path=real_aab(tmp_path / "app.aab"),
        images={"en-US": {"icon": [real_icon(tmp_path / "i.png")],
                          "phoneScreenshots": [real_screenshot(tmp_path / "s.png")]}}))


def test_a_wrong_sized_icon_fails_the_final_gate_too(tmp_path):
    with pytest.raises(ValidationHalt) as e:
        validate_spec(DeployConfig(), _spec(
            images={"en-US": {"icon": [real_png(tmp_path / "i.png", 256, 256, alpha=True)]}}))
    assert {err.code for err in e.value.errors} == {"image.dimensions"}
    assert "images.en-US.icon" in e.value.errors[0].message
