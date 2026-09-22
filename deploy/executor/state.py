"""Read current remote state, inside one edit (PRD §10A).

Data Safety has no read endpoint (discovery lists only the POST), so it is not
diffed; make_plan emits set_data_safety whenever the spec carries one, and
manufacture leaves it None until the Play Console CSV template is mapped.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import ValidationError

from ..spec import DeploymentSpec, Listing, Release
from . import client


@dataclass
class ObservedState:
    edit_id: str
    details: dict = field(default_factory=dict)            # raw AppDetails body
    listings: dict[str, Listing] = field(default_factory=dict)
    tracks: dict[str, Release | None] = field(default_factory=dict)
    bundle_version_codes: set[str] = field(default_factory=set)
    images: dict[tuple[str, str], list[str]] = field(default_factory=dict)  # (locale, type) -> sha256s


def _listing_from_body(body: dict) -> Listing | None:
    try:
        return Listing(locale=body["language"], title=body.get("title", ""),
                       short_description=body.get("shortDescription", ""),
                       full_description=body.get("fullDescription", ""))
    except ValidationError:
        return None  # e.g. an empty or legacy over-long listing: absent => set_listing emitted


def _release_from_track_body(track_body: dict | None) -> Release | None:
    releases = (track_body or {}).get("releases") or []
    if not releases:
        return None
    # Only the first release on the track is diffed, so a track holding several (a
    # completed one plus a staged inProgress one) re-emits set_track every run. That
    # over-writes rather than under-writes, so it is safe; making it exact means
    # matching by version code.
    r = releases[0]
    try:
        return Release(version_codes=[int(v) for v in r.get("versionCodes", [])],
                       status=r.get("status", "draft"), name=r.get("name", ""),
                       user_fraction=r.get("userFraction"),
                       release_notes={n["language"]: n["text"] for n in r.get("releaseNotes", [])})
    except ValidationError:
        return None


def _open_or_resume(svc, package_name: str, resume_edit_id: str | None) -> str:
    """Reuse a still-open edit after a crash; reads inside it see its staged ops."""
    if resume_edit_id and client.edit_alive(svc, package_name, resume_edit_id):
        return resume_edit_id
    return client.insert_edit(svc, package_name)["id"]


def get_state(svc, spec: DeploymentSpec, resume_edit_id: str | None = None) -> ObservedState:
    pkg = spec.package_name
    edit_id = _open_or_resume(svc, pkg, resume_edit_id)
    listings = {}
    for body in client.list_listings(svc, pkg, edit_id):
        parsed = _listing_from_body(body)
        if parsed:
            listings[parsed.locale] = parsed
    return ObservedState(
        edit_id=edit_id,
        details=client.get_edit_details(svc, pkg, edit_id),
        listings=listings,
        tracks={spec.track.track: _release_from_track_body(
            client.get_track(svc, pkg, edit_id, spec.track.track))},
        bundle_version_codes={str(b["versionCode"]) for b in client.list_bundles(svc, pkg, edit_id)},
        images={(loc, t): [i.get("sha256", "") for i in client.list_images(svc, pkg, edit_id, loc, t)]
                for loc, by_type in spec.images.items() for t in by_type},
    )
