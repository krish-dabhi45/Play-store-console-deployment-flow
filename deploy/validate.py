"""Local validation — structural + content/policy checks on a DeploymentSpec,
all before any store call (PRD §10). Schema checks already ran in Pydantic.

title_rules() is shared with manufacture.py, so the LLM repair loop is held
to exactly the rules this final gate enforces.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import DeployConfig
from .spec import DeploymentSpec

# Play Metadata policy, answer/9898842 (fetched 2026-09-18): no ranking, price,
# promotional or Play-program terms in the title.
_TITLE_PROMO = re.compile(
    r"(?i)(?<!\w)(best|top|#\s?1|number\s?(one|1)|popular|new|editor'?s\s?choice|"
    r"free|sale|discount|cash\s?back|\d+\s?%\s?off|limited\s+time|"
    r"app of the year|million downloads)(?!\w)")
_REPEATED_SPECIAL = re.compile(r"([^\w\s])\1")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")
_PNG, _JPEG = b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"


@dataclass
class ValidationError:
    code: str
    message: str


class ValidationHalt(Exception):
    def __init__(self, errors: list[ValidationError]):
        self.errors = errors
        super().__init__("; ".join(f"{e.code}: {e.message}" for e in errors))


def title_rules(title: str, brand: str = "") -> list[ValidationError]:
    """The registered app name (`brand`) is exempt from the term, caps and
    special-character rules: "New York Transit" is a name, not a promo."""
    errors = []
    rest = re.sub(re.escape(brand.strip()), " ", title, flags=re.I) if brand.strip() else title
    m = _TITLE_PROMO.search(rest)
    if m:
        errors.append(ValidationError(
            "listing.title.promo_term",
            f"title {title!r} contains {m.group(0)!r} — Play's metadata policy bars "
            f"ranking/price/promo claims in the title"))
    m = _REPEATED_SPECIAL.search(rest)
    if m:
        errors.append(ValidationError(
            "listing.title.repeated_special",
            f"title {title!r} repeats the special character {m.group(0)!r}"))
    letters = [c for c in rest if c.isalpha()]
    if len(letters) >= 4 and all(c.isupper() for c in letters):
        errors.append(ValidationError(
            "listing.title.all_caps",
            f"title {title!r} is in ALL CAPS; only the registered app name may be"))
    if _EMOJI.search(title):
        errors.append(ValidationError("listing.title.emoji", f"title {title!r} contains an emoji"))
    return errors


def _file_errors(spec: DeploymentSpec) -> list[ValidationError]:
    errors = []
    if spec.aab_path and not Path(spec.aab_path).is_file():
        errors.append(ValidationError("bundle.missing", f"aab_path {spec.aab_path!r} does not exist"))
    for locale, by_type in spec.images.items():
        for image_type, paths in by_type.items():
            for p in paths:
                try:
                    head = Path(p).read_bytes()[:8]
                except OSError:
                    errors.append(ValidationError("image.missing", f"{image_type} file {p!r} does not exist"))
                    continue
                if not (head.startswith(_PNG) or head.startswith(_JPEG)):
                    errors.append(ValidationError("image.format", f"{p!r} is not a PNG or JPEG"))
    return errors


def validate_spec(cfg: DeployConfig, spec: DeploymentSpec) -> None:
    """Raise ValidationHalt with every named error found."""
    errors: list[ValidationError] = []
    if spec.details.default_language not in spec.listings:
        errors.append(ValidationError(
            "listings.default_locale_missing",
            f"no listing for the default language {spec.details.default_language!r}"))
    if cfg.package_name and spec.package_name != cfg.package_name:
        errors.append(ValidationError(
            "spec.package_mismatch",
            f"spec targets {spec.package_name!r} but PLAY_PACKAGE_NAME pins {cfg.package_name!r}"))
    if cfg.target_track and spec.track.track != cfg.target_track:
        errors.append(ValidationError(
            "spec.track_mismatch",
            f"spec targets track {spec.track.track!r} but PLAY_TARGET_TRACK pins {cfg.target_track!r}"))
    for locale in spec.track.release.release_notes:
        if locale not in spec.listings:
            errors.append(ValidationError("track.release.notes_unknown_locale",
                                          f"release_notes locale {locale!r} has no listing"))
    for locale in spec.images:
        if locale not in spec.listings:
            errors.append(ValidationError("images.unknown_locale", f"images locale {locale!r} has no listing"))
    for listing in spec.listings.values():
        errors += title_rules(listing.title, spec.app_name)
    errors += _file_errors(spec)
    if errors:
        raise ValidationHalt(errors)
