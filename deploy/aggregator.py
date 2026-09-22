"""The aggregator: organize the manufactured listing prose together with every
other fact from the input file into ONE DeploymentSpec — the single payload the
deployer (deploy/executor) consumes.

The LLM stage (deploy/manufacture.py) writes ONLY the per-locale listing prose
(title, short/full description, release notes). This module adds everything else,
taken from the input file VERBATIM and never invented: package name, app name,
contact details, default language, track, version codes, release status and
rollout, images, the AAB path, and Data Safety (the operator's own Play Console
CSV export — filled from their answers, passed through, or left None). It is
deterministic and never calls the LLM.
"""
from __future__ import annotations

from pathlib import Path

from .data_safety import render
from .spec import AppDetails, DataSafety, DeploymentSpec, Listing, PlayInput, Release, TrackSpec


def aggregate(inp: PlayInput, prose: dict[str, dict]) -> DeploymentSpec:
    """Merge one `{locale: listing-prose}` map with the input-file facts into a
    DeploymentSpec. Each `prose[locale]` carries the LLM's `title`,
    `shortDescription`, `description` and `whatsNew`.

    Raises `data_safety.DataSafetyError` if filling the Data Safety CSV fails, and
    pydantic `ValidationError` if the organized spec is not schema-valid; the
    manufacture flow turns either into one PipelineHalt."""
    r = inp.release
    media = inp.media.by_type()
    # The question ids come only from the operator's Play Console export; this repo
    # never invents them. With `answers`, that export is the TEMPLATE and its
    # "Response value" column is filled deterministically (values, not ids); without
    # `answers`, the file is sent exactly as written; with neither, nothing is sent.
    csv_path = inp.data_safety.csv_path
    if csv_path:
        template = Path(csv_path).read_text(encoding="utf-8-sig")
        csv_text = render(template, inp.data_safety.answers) if inp.data_safety.answers else template
        data_safety = DataSafety(safety_labels_csv=csv_text)
    else:
        data_safety = None
    return DeploymentSpec(
        package_name=inp.app.package_name,
        app_name=inp.app.name,
        aab_path=r.aab_path,
        details=AppDetails(contact_email=inp.contact.email, contact_website=inp.contact.website,
                           contact_phone=inp.contact.phone, default_language=inp.app.default_locale),
        listings={loc: Listing(locale=loc, title=p["title"], short_description=p["shortDescription"],
                               full_description=p["description"]) for loc, p in prose.items()},
        images={inp.app.default_locale: media} if media else {},
        track=TrackSpec(track=r.track, release=Release(
            version_codes=r.version_codes, status=r.status, name=r.name,
            user_fraction=r.user_fraction, all_countries=r.all_countries,
            release_notes={loc: p["whatsNew"] for loc, p in prose.items() if p["whatsNew"]})),
        data_safety=data_safety,
    )
