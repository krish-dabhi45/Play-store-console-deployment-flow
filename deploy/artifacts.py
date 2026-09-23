"""What a file IS, read from its bytes: the app bundle and the store images.

Called by both gates — input_validator.py on the input file, validate.py on the
spec — so they cannot disagree. They used to: the front gate read an image's real
IHDR while validate_spec checked only the first eight bytes, so a spec that had
not come through the front gate carried images straight to Google.
"""
from __future__ import annotations

import struct
import zipfile
from pathlib import Path

from .listing_text import Finding

_PNG_MAGIC, _JPEG_MAGIC = b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"
PNG_RGB, PNG_RGBA = 2, 6                      # IHDR colour types

# Play Console Help answer/9866151.
ICON_SIZE = (512, 512)
ICON_MAX_BYTES = 1024 * 1024
FEATURE_GRAPHIC_SIZE = (1024, 500)
SCREENSHOT_SIDES = {"phoneScreenshots": (320, 3840),
                    "sevenInchScreenshots": (1080, 7680),
                    "tenInchScreenshots": (1080, 7680)}

# An .aab is a zip written by bundletool. BundleConfig.pb at the root is what
# distinguishes it from an APK.
_AAB_MARKER = "BundleConfig.pb"
_AAB_BASE_MANIFEST = "base/manifest/AndroidManifest.xml"
_APK_MARKERS = ("AndroidManifest.xml", "classes.dex")
_BUILD_HINT = "build one with `./gradlew bundleRelease`"


def image_info(data: bytes) -> tuple[str, int, int, int | None, int | None] | None:
    """(format, width, height, png bit depth, png colour type), or None if this is
    neither a PNG nor a JPEG with a readable size."""
    if data.startswith(_PNG_MAGIC) and data[12:16] == b"IHDR" and len(data) >= 26:
        w, h = struct.unpack(">II", data[16:24])
        return "png", w, h, data[24], data[25]
    if data.startswith(_JPEG_MAGIC):
        i = 2
        while i + 9 <= len(data):
            if data[i] != 0xFF:
                return None
            marker = data[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return "jpeg", w, h, None, None
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                i += 2
                continue
            (length,) = struct.unpack(">H", data[i + 2:i + 4])
            i += 2 + length
    return None


def image_findings(image_type: str, path: str, field: str | None = None) -> list[Finding]:
    field = field or f"media.{image_type}"
    try:
        data = Path(path).read_bytes()
    except OSError:
        return [Finding(field, "image.missing", f"{path!r} does not exist")]
    info = image_info(data)
    if info is None:
        return [Finding(field, "image.format", f"{path!r} is not a PNG or JPEG with a readable size")]
    fmt, w, h, depth, colour = info
    out: list[Finding] = []
    if image_type == "icon":
        if (w, h) != ICON_SIZE:
            out.append(Finding(field, "image.dimensions", f"{path!r} is {w}x{h}; the icon must be 512x512"))
        if (fmt, depth, colour) != ("png", 8, PNG_RGBA):
            out.append(Finding(field, "image.color",
                               f"{path!r}: the icon must be a 32-bit PNG with alpha"))
        if len(data) > ICON_MAX_BYTES:
            out.append(Finding(field, "image.too_large",
                               f"{path!r} is {len(data)} bytes; the icon max is {ICON_MAX_BYTES}"))
        return out
    if image_type == "featureGraphic":
        if (w, h) != FEATURE_GRAPHIC_SIZE:
            out.append(Finding(field, "image.dimensions",
                               f"{path!r} is {w}x{h}; the feature graphic must be 1024x500"))
    else:
        lo, hi = SCREENSHOT_SIDES[image_type]
        if min(w, h) < lo or max(w, h) > hi:
            out.append(Finding(field, "image.dimensions",
                               f"{path!r} is {w}x{h}; each side must be {lo}-{hi} px"))
    if fmt == "png" and (depth, colour) != (8, PNG_RGB):
        out.append(Finding(field, "image.color", f"{path!r}: must be JPEG or a 24-bit PNG with no alpha"))
    return out


# The permission Play's Advertising ID declaration is about. SDKs that read the ID
# (Play Services ads / measurement, most attribution SDKs) merge it into the app's
# manifest on their own, so the bundle's merged manifests are the ground truth, not
# the app's source manifest. The bundle stores manifests as protobuf XML, where the
# permission name is a plain UTF-8 string.
_AD_ID_PERMISSION = b"com.google.android.gms.permission.AD_ID"


def bundle_uses_advertising_id(path: str) -> bool | None:
    """True when any module's manifest in the bundle declares the AD_ID permission,
    False when none does, None when the bundle cannot be read."""
    try:
        with zipfile.ZipFile(path) as z:
            manifests = [n for n in z.namelist() if n.endswith("/manifest/AndroidManifest.xml")]
            if not manifests:
                return None
            return any(_AD_ID_PERMISSION in z.read(n) for n in manifests)
    except (zipfile.BadZipFile, OSError):
        return None


def bundle_findings(path: str, field: str = "release.aab_path") -> list[Finding]:
    """Existence is not enough: any file renamed .aab used to pass, and the mistake
    then cost a full upload before Google rejected it."""
    p = Path(path)
    if not p.is_file():
        return [Finding(field, "bundle.missing", f"{path!r} does not exist")]
    if p.stat().st_size == 0:
        return [Finding(field, "bundle.empty", f"{path!r} is empty")]
    try:
        with zipfile.ZipFile(p) as z:
            names = set(z.namelist())
    except (zipfile.BadZipFile, OSError):
        return [Finding(field, "bundle.not_a_bundle",
                        f"{path!r} is not a zip, so it is not an Android App Bundle — {_BUILD_HINT}")]
    if _AAB_MARKER in names:
        if _AAB_BASE_MANIFEST not in names:
            return [Finding(field, "bundle.no_base_module",
                            f"{path!r} has {_AAB_MARKER} but no {_AAB_BASE_MANIFEST}")]
        return []
    if all(m in names for m in _APK_MARKERS):
        return [Finding(field, "bundle.is_an_apk",
                        f"{path!r} is an APK, not an App Bundle — {_BUILD_HINT}")]
    return [Finding(field, "bundle.not_a_bundle",
                    f"{path!r} is a zip but has no {_AAB_MARKER} — {_BUILD_HINT}")]
