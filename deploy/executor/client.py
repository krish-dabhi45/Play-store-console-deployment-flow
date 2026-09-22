"""Thin typed wrappers over edits.* and applications.dataSafety (PRD §3, §11A).

Field names verified against the live androidpublisher v3 discovery document
(https://androidpublisher.googleapis.com/$discovery/rest?version=v3):
Listing{language, title, shortDescription, fullDescription}, Track{track,
releases[]}, TrackRelease{versionCodes[str], status, userFraction,
releaseNotes[{language,text}], countryTargeting}, AppDetails{contactEmail,
defaultLanguage, contactWebsite, contactPhone}, Bundle{versionCode, sha256,
sha1}, Image{id, url, sha1, sha256}, SafetyLabelsUpdateRequest{safetyLabels}.
tests/deploy/test_wire.py pins every request this module emits.
"""
from __future__ import annotations

from ..spec import AppDetails, DataSafety, Listing, Release


def insert_edit(svc, package_name: str) -> dict:
    return svc.edits().insert(packageName=package_name, body={}).execute()


def get_edit_details(svc, package_name: str, edit_id: str) -> dict:
    return svc.edits().details().get(packageName=package_name, editId=edit_id).execute()


def list_listings(svc, package_name: str, edit_id: str) -> list[dict]:
    resp = svc.edits().listings().list(packageName=package_name, editId=edit_id).execute()
    return resp.get("listings", [])


def _is_404(exc: Exception) -> bool:
    resp = getattr(exc, "resp", None)
    return resp is not None and getattr(resp, "status", None) == 404


def edit_alive(svc, package_name: str, edit_id: str) -> bool:
    """True if the edit still exists on Google (not expired/committed/abandoned)."""
    from googleapiclient.errors import HttpError
    try:
        svc.edits().get(packageName=package_name, editId=edit_id).execute()
        return True
    except HttpError as e:
        if _is_404(e):
            return False
        raise


def get_track(svc, package_name: str, edit_id: str, track: str) -> dict | None:
    from googleapiclient.errors import HttpError
    try:
        return svc.edits().tracks().get(packageName=package_name, editId=edit_id, track=track).execute()
    except HttpError as e:
        if _is_404(e):   # a fresh app has no release on the track yet
            return None
        raise


def list_bundles(svc, package_name: str, edit_id: str) -> list[dict]:
    resp = svc.edits().bundles().list(packageName=package_name, editId=edit_id).execute()
    return resp.get("bundles", [])


def upload_bundle(svc, package_name: str, edit_id: str, aab_path: str) -> dict:
    from googleapiclient.http import MediaFileUpload
    media = MediaFileUpload(aab_path, mimetype="application/octet-stream", resumable=True)
    return svc.edits().bundles().upload(
        packageName=package_name, editId=edit_id, media_body=media).execute()


def listing_to_body(listing: Listing) -> dict:
    return {
        "language": listing.locale,
        "title": listing.title,
        "shortDescription": listing.short_description,
        "fullDescription": listing.full_description,
    }


def set_listing(svc, package_name: str, edit_id: str, listing: Listing) -> dict:
    return svc.edits().listings().update(
        packageName=package_name, editId=edit_id, language=listing.locale,
        body=listing_to_body(listing)).execute()


def release_to_body(release: Release) -> dict:
    body: dict = {
        "versionCodes": [str(v) for v in release.version_codes],
        "status": release.status,
    }
    if release.name:
        body["name"] = release.name
    if release.user_fraction is not None:
        body["userFraction"] = release.user_fraction
    if release.release_notes:
        body["releaseNotes"] = [
            {"language": locale, "text": text}
            for locale, text in release.release_notes.items()
        ]
    # countryTargeting is accepted ONLY on a staged rollout (inProgress/halted) —
    # Google rejects it on a draft or completed release with "Country targeting is
    # only supported for staged releases." For those, every country is the implicit
    # default, so the field is omitted; all_countries then only shapes a staged rollout.
    if release.all_countries and release.status in ("inProgress", "halted"):
        body["countryTargeting"] = {"includeRestOfWorld": True}
    return body


def set_track(svc, package_name: str, edit_id: str, track: str, release: Release) -> dict:
    body = {"track": track, "releases": [release_to_body(release)]}
    return svc.edits().tracks().update(
        packageName=package_name, editId=edit_id, track=track, body=body).execute()


def details_to_body(details: AppDetails) -> dict:
    return {"contactEmail": details.contact_email, "contactWebsite": details.contact_website,
            "contactPhone": details.contact_phone, "defaultLanguage": details.default_language}


def set_details(svc, package_name: str, edit_id: str, details: AppDetails) -> dict:
    return svc.edits().details().patch(
        packageName=package_name, editId=edit_id, body=details_to_body(details)).execute()


def list_images(svc, package_name: str, edit_id: str, language: str, image_type: str) -> list[dict]:
    resp = svc.edits().images().list(packageName=package_name, editId=edit_id,
                                     language=language, imageType=image_type).execute()
    return resp.get("images", [])


def replace_images(svc, package_name: str, edit_id: str, language: str, image_type: str,
                   paths: list[str]) -> list[dict]:
    """deleteall + upload in order: the only way to set an exact, ordered set.

    Returns the stored Image resource per path, in the same order — its `sha256`
    is how Google hashed what it kept, which is what a later diff must compare."""
    from googleapiclient.http import MediaFileUpload
    svc.edits().images().deleteall(packageName=package_name, editId=edit_id,
                                   language=language, imageType=image_type).execute()
    stored = []
    for p in paths:
        mime = "image/png" if p.lower().endswith(".png") else "image/jpeg"
        resp = svc.edits().images().upload(
            packageName=package_name, editId=edit_id, language=language,
            imageType=image_type, media_body=MediaFileUpload(p, mimetype=mime)).execute()
        stored.append((resp or {}).get("image") or {})
    return stored


def validate_edit(svc, package_name: str, edit_id: str) -> dict:
    return svc.edits().validate(packageName=package_name, editId=edit_id).execute()


def commit_edit(svc, package_name: str, edit_id: str) -> dict:
    return svc.edits().commit(packageName=package_name, editId=edit_id).execute()


def delete_edit(svc, package_name: str, edit_id: str) -> None:
    svc.edits().delete(packageName=package_name, editId=edit_id).execute()


def set_data_safety(svc, package_name: str, data_safety: DataSafety) -> dict:
    body = {"safetyLabels": data_safety.safety_labels_csv}
    return svc.applications().dataSafety(packageName=package_name, body=body).execute()
