"""Front gate: runs on the raw input file before any LLM call, so a bad input
costs zero LLM budget. It rejects; it never fixes or defaults. Every finding is
collected before raising InputBlocked."""
from __future__ import annotations

import csv
import io
import json
import struct
from pathlib import Path

from pydantic import ValidationError as PydanticError

from .config import DeployConfig
from .errors import InputBlocked
from .listing_text import Finding
from .spec import IMAGE_MAX, PlayInput, Release

_PNG, _JPEG = b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"
_PNG_RGB, _PNG_RGBA = 2, 6

# Play Console Help answer/9866151 (fetched 2026-09-18).
ICON_SIZE = (512, 512)
ICON_MAX_BYTES = 1024 * 1024
FEATURE_GRAPHIC_SIZE = (1024, 500)
SCREENSHOT_SIDES = {"phoneScreenshots": (320, 3840),
                    "sevenInchScreenshots": (1080, 7680),
                    "tenInchScreenshots": (1080, 7680)}

# The columns Google's Data Safety export carries (Play Console Help
# answer/10787469). These two are the machine-readable pair the importer reads;
# the others in the template are labels for the human and are not required here,
# so a template revision that adds or renames a label column still loads.
DATA_SAFETY_REQUIRED_COLUMNS = ("Question ID (machine readable)", "Response (machine readable)")


def data_safety_findings(path: str) -> list[Finding]:
    """Shape-check the operator's exported Data Safety CSV. It is never rewritten:
    Google's importer reads the question ids in it, and this repo has no way to
    produce or correct them, so the only safe handling is verbatim passthrough of
    a file that at least parses and carries the machine-readable columns."""
    field = "data_safety.csv_path"
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError:
        return [Finding(field, "csv.missing", f"{path!r} does not exist")]
    except UnicodeDecodeError:
        return [Finding(field, "csv.encoding", f"{path!r} is not UTF-8 text")]
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as e:
        return [Finding(field, "csv.unparsable", f"{path!r}: {e}")]
    if not rows:
        return [Finding(field, "csv.empty", f"{path!r} is empty")]
    header = [c.strip() for c in rows[0]]
    missing = [c for c in DATA_SAFETY_REQUIRED_COLUMNS if c not in header]
    if missing:
        return [Finding(field, "csv.columns",
                        f"{path!r} is missing the column(s) {missing} — export it from Play "
                        f"Console (App content -> Data safety -> Export to CSV) and fill that "
                        f"file in; found {header}")]
    if len(rows) < 2 or not any(any(c.strip() for c in r) for r in rows[1:]):
        return [Finding(field, "csv.no_answers",
                        f"{path!r} has the header but no answered rows")]
    return []


def image_info(data: bytes) -> tuple[str, int, int, int | None, int | None] | None:
    """(format, width, height, png bit depth, png colour type) from the file
    bytes; None if it is neither a PNG nor a JPEG with a readable size."""
    if data.startswith(_PNG) and data[12:16] == b"IHDR" and len(data) >= 26:
        width, height = struct.unpack(">II", data[16:24])
        return "png", width, height, data[24], data[25]
    if data.startswith(_JPEG):
        i = 2
        while i + 9 <= len(data):
            if data[i] != 0xFF:
                return None
            marker = data[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", data[i + 5:i + 9])
                return "jpeg", width, height, None, None
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                i += 2
                continue
            (length,) = struct.unpack(">H", data[i + 2:i + 4])
            i += 2 + length
    return None


def _image_findings(image_type: str, path: str) -> list[Finding]:
    field = f"media.{image_type}"
    try:
        data = Path(path).read_bytes()
    except OSError:
        return [Finding(field, "image.missing", f"{path!r} does not exist")]
    info = image_info(data)
    if info is None:
        return [Finding(field, "image.format", f"{path!r} is not a PNG or JPEG")]
    fmt, w, h, depth, colour = info
    out = []
    if image_type == "icon":
        if (w, h) != ICON_SIZE:
            out.append(Finding(field, "image.dimensions", f"{path!r} is {w}x{h}; the icon must be 512x512"))
        if (fmt, depth, colour) != ("png", 8, _PNG_RGBA):
            out.append(Finding(field, "image.color",
                               f"{path!r}: the icon must be a 32-bit PNG with alpha (RGBA, 8 bits per channel)"))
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
    if fmt == "png" and (depth, colour) != (8, _PNG_RGB):
        out.append(Finding(field, "image.color",
                           f"{path!r}: must be JPEG or a 24-bit PNG with no alpha (RGB, 8 bits per channel)"))
    return out


def validate_input(raw: dict, cfg: DeployConfig) -> PlayInput:
    try:
        inp = PlayInput.model_validate(raw)
    except PydanticError as e:
        raise InputBlocked([
            Finding(".".join(str(p) for p in err["loc"]) or "input", "schema", err["msg"])
            for err in e.errors()]) from None

    findings: list[Finding] = []
    if cfg.package_name and inp.app.package_name != cfg.package_name:
        findings.append(Finding("app.package_name", "spec.package_mismatch",
                                f"input targets {inp.app.package_name!r} but PLAY_PACKAGE_NAME "
                                f"pins {cfg.package_name!r}"))
    r = inp.release
    if cfg.target_track and r.track != cfg.target_track:
        findings.append(Finding("release.track", "spec.track_mismatch",
                                f"input targets track {r.track!r} but PLAY_TARGET_TRACK "
                                f"pins {cfg.target_track!r}"))
    try:
        Release(version_codes=r.version_codes, status=r.status, user_fraction=r.user_fraction)
    except PydanticError as e:
        findings += [Finding("release.user_fraction", "release.rollout",
                             err["msg"].removeprefix("Value error, ")) for err in e.errors()]
    if r.aab_path and not Path(r.aab_path).is_file():
        findings.append(Finding("release.aab_path", "bundle.missing", f"{r.aab_path!r} does not exist"))
    if inp.data_safety.csv_path:
        findings += data_safety_findings(inp.data_safety.csv_path)
    for image_type, paths in inp.media.by_type().items():
        if len(paths) > IMAGE_MAX[image_type]:
            findings.append(Finding(f"media.{image_type}", "image.count",
                                    f"{len(paths)} files > max {IMAGE_MAX[image_type]}"))
        for p in paths:
            findings += _image_findings(image_type, p)
    if findings:
        raise InputBlocked(findings)
    return inp


def load_input(path: str, cfg: DeployConfig) -> PlayInput:
    p = Path(path)
    if not p.is_file():
        raise InputBlocked([Finding("input", "missing", f"{path} does not exist")])
    try:
        raw = json.loads(p.read_text())
    except ValueError as e:
        raise InputBlocked([Finding("input", "not_json", str(e))]) from None
    return validate_input(raw, cfg)
