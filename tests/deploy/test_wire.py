"""Wire contract: the exact HTTP method, path and JSON body of every request
deploy/executor/client.py sends, produced by Google's own client library from
Google's published androidpublisher v3 discovery document (pinned next to this
file, revision in REVISION). No network: the transport records instead of sending.

What this proves: our calls exist in Google's API, with valid parameters and
field names. What it cannot prove: that Google's servers ACCEPT them for a
given app — that needs PLAY_LIVE_DRYRUN (test_apply_dryrun.py).
Refresh the pin: curl -s 'https://androidpublisher.googleapis.com/$discovery/rest?version=v3'
"""
import json
from pathlib import Path

import httplib2
import pytest
from googleapiclient.discovery import build_from_document
from googleapiclient.http import HttpMock

from deploy.executor import client

from .conftest import make_spec

DOC = Path(__file__).with_name("androidpublisher_v3_discovery.json")
REVISION = "20260916"
P, E = "com.acme.habits", "E1"
BASE = f"/androidpublisher/v3/applications/{P}"


class Recorder(HttpMock):
    def __init__(self):
        super().__init__(None, {"status": "200"})
        self.log = []

    def request(self, uri, method="GET", body=None, headers=None, **_):
        path = uri.split("googleapis.com", 1)[-1].split("?")[0] if "googleapis.com" in uri else uri
        self.log.append((method, path, json.loads(body) if isinstance(body, str) and body else None))
        return (httplib2.Response({"status": "200", "location": "https://upload.session/1"}),
                b'{"id": "E1"}')


@pytest.fixture
def wire(tmp_path):
    rec = Recorder()
    svc = build_from_document(DOC.read_text(), http=rec)
    for name in ("app.aab", "a.png"):
        (tmp_path / name).write_bytes(b"x")
    return svc, rec, tmp_path


def test_pinned_discovery_revision():
    assert json.loads(DOC.read_text())["revision"] == REVISION


def test_every_request_matches_googles_contract(wire):
    svc, rec, tmp = wire
    spec = make_spec(status="inProgress", user_fraction=0.2)
    expected = [
        (lambda: client.insert_edit(svc, P),                ("POST", f"{BASE}/edits", {})),
        (lambda: client.edit_alive(svc, P, E),               ("GET", f"{BASE}/edits/E1", None)),
        (lambda: client.get_edit_details(svc, P, E),         ("GET", f"{BASE}/edits/E1/details", None)),
        (lambda: client.list_listings(svc, P, E),            ("GET", f"{BASE}/edits/E1/listings", None)),
        (lambda: client.get_track(svc, P, E, "internal"),    ("GET", f"{BASE}/edits/E1/tracks/internal", None)),
        (lambda: client.list_bundles(svc, P, E),             ("GET", f"{BASE}/edits/E1/bundles", None)),
        (lambda: client.list_images(svc, P, E, "en-US", "phoneScreenshots"),
         ("GET", f"{BASE}/edits/E1/listings/en-US/phoneScreenshots", None)),
        (lambda: client.set_details(svc, P, E, spec.details),
         ("PATCH", f"{BASE}/edits/E1/details",
          {"contactEmail": "dev@acme.com", "contactWebsite": "https://acme.com",
           "contactPhone": "", "defaultLanguage": "en-US"})),
        (lambda: client.set_listing(svc, P, E, spec.listings["en-US"]),
         ("PUT", f"{BASE}/edits/E1/listings/en-US",
          {"language": "en-US", "title": "Habits: Streak Tracker",
           "shortDescription": "Track habits offline.",
           "fullDescription": "A fast, private, offline habit tracker."})),
        (lambda: client.set_track(svc, P, E, "internal", spec.track.release),
         ("PUT", f"{BASE}/edits/E1/tracks/internal",
          {"track": "internal", "releases": [{
              "versionCodes": ["42"], "status": "inProgress", "userFraction": 0.2,
              "releaseNotes": [{"language": "en-US", "text": "First internal build."}]}]})),
        (lambda: client.validate_edit(svc, P, E),            ("POST", f"{BASE}/edits/E1:validate", None)),
        (lambda: client.commit_edit(svc, P, E),              ("POST", f"{BASE}/edits/E1:commit", None)),
        (lambda: client.delete_edit(svc, P, E),              ("DELETE", f"{BASE}/edits/E1", None)),
        (lambda: client.set_data_safety(svc, P, spec.data_safety),
         ("POST", f"{BASE}/dataSafety", {"safetyLabels": spec.data_safety.safety_labels_csv})),
    ]
    for call, want in expected:
        n = len(rec.log)
        call()
        assert rec.log[n:] == [want]


def test_uploads_use_the_media_endpoints(wire):
    svc, rec, tmp = wire
    client.upload_bundle(svc, P, E, str(tmp / "app.aab"))
    assert [(m, p) for m, p, _ in rec.log] == [
        ("POST", f"/upload{BASE}/edits/E1/bundles"),   # resumable session start
        ("PUT", "https://upload.session/1"),           # bytes
    ]
    rec.log.clear()
    client.replace_images(svc, P, E, "en-US", "phoneScreenshots", [str(tmp / "a.png")])
    assert [(m, p) for m, p, _ in rec.log] == [
        ("DELETE", f"{BASE}/edits/E1/listings/en-US/phoneScreenshots"),
        ("POST", f"/upload{BASE}/edits/E1/listings/en-US/phoneScreenshots"),
    ]


def test_unknown_parameter_is_rejected_by_the_contract(wire):
    svc, _, _ = wire   # proves the recorder is not a rubber stamp: the library enforces discovery
    with pytest.raises(TypeError):
        svc.edits().listings().update(packageName=P, editId=E, language="en-US", locale="x", body={})
