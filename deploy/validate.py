"""Local validation — structural + content/policy checks on a DeploymentSpec,
all before any store call (PRD §10). Schema checks already ran in Pydantic.

title_rules() is shared with manufacture.py, so the LLM repair loop is held
to exactly the rules this final gate enforces.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .artifacts import bundle_findings, image_findings
from .config import DeployConfig
from .listing_text import _STOPWORDS, EMOJI as _EMOJI, check_ai_residue
from .spec import DeploymentSpec

# Play Metadata policy, answer/9898842 (fetched 2026-09-18): no ranking, price,
# promotional or Play-program terms in the title. Store listing best practices,
# answer/13393723 (fetched 2026-09-23): "Words like 'Free' and 'No Ads' promote deals."
_TITLE_PROMO = re.compile(
    r"(?i)(?<!\w)(best|top|#\s?1|number\s?(one|1)|popular|new|editor'?s\s?choice|"
    r"free|no[\s-]?ads|sale|discount|cash\s?back|\d+\s?%\s?off|limited\s+time|"
    r"app of the year|million downloads)(?!\w)")
_REPEATED_SPECIAL = re.compile(r"([^\w\s])\1")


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
            f"title {title!r} contains {m.group(0)!r}; Play's metadata policy bars "
            f"ranking, price and promo claims in the title"))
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
    # Play's metadata policy bars "repetitive ... keywords"; in 30 characters a
    # repeated word is also a search word the title could have held instead.
    seen: dict[str, int] = {}
    for w in re.findall(r"[a-z0-9]+", title.lower()):
        if len(w) >= 3 and w not in _STOPWORDS:
            seen[w] = seen.get(w, 0) + 1
    repeated = sorted(w for w, n in seen.items() if n > 1)
    if repeated:
        errors.append(ValidationError(
            "listing.title.repeated_word",
            f"title {title!r} uses {', '.join(repeated)} twice; use each word once and spend "
            f"the characters on another search word from the input"))
    return errors


def _file_errors(spec: DeploymentSpec) -> list[ValidationError]:
    """Bundle and images, by the rules the front gate applied to the input file. A
    spec can reach here without passing that gate — written by hand, or made before
    a rule existed — so the checks are repeated, not assumed."""
    findings = bundle_findings(spec.aab_path) if spec.aab_path else []
    for locale, by_type in spec.images.items():
        for image_type, paths in by_type.items():
            for p in paths:
                findings += image_findings(image_type, p, field=f"images.{locale}.{image_type}")
    return [ValidationError(f.code, f"{f.field}: {f.message}") for f in findings]


def _ai_residue_errors(spec: DeploymentSpec) -> list[ValidationError]:
    """The text that ships, held to the repair loop's AI-residue rule — a spec edited
    by hand, or made before the rule existed, is checked here, not assumed clean."""
    texts = [(f"listings.{loc}.{name}", getattr(listing, name))
             for loc, listing in spec.listings.items()
             for name in ("title", "short_description", "full_description")]
    texts += [(f"track.release.release_notes.{loc}", text)
              for loc, text in spec.track.release.release_notes.items()]
    return [ValidationError("listing.ai_generated", f"{f.field}: {f.message}")
            for field, text in texts for f in check_ai_residue(field, text)]


def validate_spec(cfg: DeployConfig, spec: DeploymentSpec) -> None:
    """Raise ValidationHalt with every named error found."""
    errors: list[ValidationError] = []
    if spec.details.default_language not in spec.listings:
        errors.append(ValidationError(
            "listings.default_locale_missing",
            f"no listing for the default language {spec.details.default_language!r}"))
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
    errors += _ai_residue_errors(spec)
    errors += _file_errors(spec)
    if errors:
        raise ValidationHalt(errors)
