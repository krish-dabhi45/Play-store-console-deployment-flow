"""Deterministic diff: DeploymentSpec vs remote ObservedState -> ordered Ops
(PRD §10A). Op order never changes; only which ops are emitted varies."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from ..config import DeployConfig
from ..spec import DeploymentSpec, Release
from .client import details_to_body
from .state import ObservedState

EDIT_OP_KINDS = frozenset({"upload_bundle", "set_details", "set_listing", "set_images", "set_track"})
# Phases whose work happens OUTSIDE the edit, so abandoning an edit does not undo
# them. Everything else is staged inside the edit and dies with it.
NON_EDIT_PHASES = frozenset({"data_safety"})


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def images_differ(paths: list[str], observed_shas: list[str], known: dict[str, str]) -> bool:
    """`known` maps a local file's sha256 to the sha256 Google reported when we
    uploaded it. Unknown files fall back to their own hash, which is the right
    guess for an image Play stores verbatim and is corrected the first time we
    upload one it re-encodes — so a re-encoding app stops re-uploading every
    deploy after its first."""
    return [known.get(sha, sha) for sha in (_sha256(p) for p in paths)] != observed_shas


@dataclass
class Op:
    # set_data_safety | upload_bundle | set_details | set_listing | set_images | set_track | commit
    kind: str
    key: str   # unique phase key, e.g. "set_listing:en-US" (drives runstate skip)
    payload: dict = field(default_factory=dict)
    irreversible: bool = False


@dataclass
class Plan:
    ops: list[Op] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # operator-facing plan remarks

    def has(self, kind: str) -> bool:
        return any(op.kind == kind for op in self.ops)

    def edit_ops(self) -> list[Op]:
        return [op for op in self.ops if op.kind in EDIT_OP_KINDS]

    def irreversible_ops(self) -> list[Op]:
        return [op for op in self.ops if op.irreversible]


def release_differs(observed: Release | None, desired: Release) -> bool:
    if observed is None:
        return True
    return (
        [str(v) for v in observed.version_codes] != [str(v) for v in desired.version_codes]
        or observed.status != desired.status
        # a desired name of "" means "let Google name it", so it never counts as a diff
        or (desired.name and observed.name != desired.name)
        or observed.user_fraction != desired.user_fraction
        or observed.release_notes != desired.release_notes
    )


def make_plan(cfg: DeployConfig, spec: DeploymentSpec, observed: ObservedState,
              known_image_shas: dict[str, str] | None = None) -> Plan:
    known = known_image_shas or {}
    ops: list[Op] = []
    notes: list[str] = []

    # No read endpoint for Data Safety -> always write-if-provided; runstate
    # prevents a re-POST within a run. Listed first: it executes before the edit.
    if spec.data_safety:
        ops.append(Op("set_data_safety", "data_safety",
                       {"data_safety": spec.data_safety}, irreversible=False))

    if spec.aab_path and spec.track.release.version_codes:
        wanted = str(spec.track.release.version_codes[0])
        if wanted not in observed.bundle_version_codes:
            ops.append(Op("upload_bundle", "upload_bundle",
                           {"aab_path": spec.aab_path}, irreversible=False))

    wanted_details = details_to_body(spec.details)
    if any(observed.details.get(k, "") != v for k, v in wanted_details.items()):
        ops.append(Op("set_details", "set_details", {"details": spec.details}))

    for locale, listing in spec.listings.items():
        if observed.listings.get(locale) != listing:
            ops.append(Op("set_listing", f"set_listing:{locale}",
                           {"listing": listing}, irreversible=False))

    for locale, by_type in spec.images.items():
        for image_type, paths in by_type.items():
            if images_differ(paths, observed.images.get((locale, image_type), []), known):
                ops.append(Op("set_images", f"set_images:{locale}:{image_type}",
                              {"locale": locale, "image_type": image_type, "paths": paths}))

    track_name = spec.track.track
    codes = [str(c) for c in spec.track.release.version_codes]
    # A track release may only name a bundle Google already holds. Its codes will
    # exist at commit iff this run uploads a bundle, or they are already on the store.
    # If neither, there is no releasable bundle: this is a store-listing/details
    # update (the aab-less path), so the track is left untouched rather than sent a
    # release that would 404 at commit.
    codes_will_exist = any(op.kind == "upload_bundle" for op in ops) or all(
        c in observed.bundle_version_codes for c in codes)
    observed_release = observed.tracks.get(track_name)
    if not codes_will_exist:
        notes.append(
            f"no bundle carries version code(s) {', '.join(codes)} and they are not on "
            f"the store — deploying details/listing only, not publishing a release on "
            f"track {track_name!r} (set release.aab_path to also release).")
    elif release_differs(observed_release, spec.track.release):
        release = spec.track.release
        irreversible = track_name == "production" or (
            release.user_fraction is not None and release.user_fraction < 1
        )
        ops.append(Op("set_track", f"set_track:{track_name}",
                       {"track": track_name, "release": release},
                       irreversible=irreversible))

    if any(op.kind in EDIT_OP_KINDS for op in ops):
        # The commit is irreversible only when it PUBLISHES a release to production —
        # a listing/details/images-only commit is a reversible store edit even on
        # production, so it must not carry the release-grade gate or the "IRREVERSIBLE"
        # label. (The production release itself is gated via its own set_track op.)
        publishes_release = any(op.kind == "set_track" for op in ops)
        ops.append(Op("commit", "committed", {},
                       irreversible=publishes_release and track_name == "production"))

    return Plan(ops, notes)


def unsatisfiable_version_codes(spec, observed, plan: Plan) -> list[str]:
    """Version codes a PLANNED release points at that will not exist when it commits.

    A track release may only reference a bundle Google already holds. make_plan only
    plans set_track when the codes will exist (an upload in this run, or already on
    the store), so on a well-formed plan this finds nothing; it stays as a last-line
    consistency check, so a set_track that somehow slips through unsatisfiable is
    stopped here — before any edit — rather than at commit, where the failure arrives
    as a 404 that reads like a MISSING APP and sends the operator off to create a
    second shell. When no release is planned (the aab-less listing-only path) there is
    nothing to satisfy, so this stays quiet."""
    if not plan.has("set_track") or plan.has("upload_bundle"):
        return []          # no release planned, or the upload supplies the code it names
    return [str(c) for c in spec.track.release.version_codes
            if str(c) not in observed.bundle_version_codes]
