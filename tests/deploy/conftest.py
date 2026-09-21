"""Shared fixtures + a fake androidpublisher service.

FakeSvc mimics the discovery-built client's call shape —
svc.edits().listings().update(packageName=…, editId=…, body=…).execute() — and
records the dotted method path of every .execute(). Responses are keyed by that
path; a value may be a plain result, an HttpError to raise, or a callable(kw)
so a test can fail a step once and succeed on retry.
"""
import io
import json
import struct
import zipfile
import zlib
from pathlib import Path

import httplib2
import pytest
from googleapiclient.errors import HttpError

from deploy.config import DeployConfig
from deploy.spec import AppDetails, DataSafety, DeploymentSpec, Listing, Release, TrackSpec

_UNSET = object()

# Real artifacts. deploy/artifacts.py reads an image's IHDR and the bundle's zip
# directory, so b"aab" or eight PNG magic bytes are rejected — as Google rejects
# them. These build genuine files so fixtures exercise what an operator would hand us.

def _png_bytes(width: int, height: int, *, alpha: bool) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    pixel = bytes((40, 90, 160)) + (b"\xff" if alpha else b"")
    raw = (b"\x00" + pixel * width) * height          # filter byte 0 = None
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def _aab_bytes() -> bytes:
    """Zip with the entries that make a file an App Bundle, not an APK. Contents
    are placeholders: shaped like a bundle so the local checks run honestly."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("BundleConfig.pb", b"\x00placeholder")
        z.writestr("base/manifest/AndroidManifest.xml", b"\x00placeholder")
        z.writestr("base/dex/classes.dex", b"\x00placeholder")
    return buf.getvalue()


def real_aab(path) -> str:
    Path(path).write_bytes(_aab_bytes())
    return str(path)


def real_png(path, width: int, height: int, *, alpha: bool = False) -> str:
    Path(path).write_bytes(_png_bytes(width, height, alpha=alpha))
    return str(path)


def real_icon(path) -> str:
    return real_png(path, 512, 512, alpha=True)        # Play: 512x512, 32-bit with alpha


def real_screenshot(path) -> str:
    return real_png(path, 1080, 1920)                  # Play: 320-3840 px per side


def real_feature_graphic(path) -> str:
    return real_png(path, 1024, 500)                   # Play: exactly 1024x500




def http_error(status: int, message: str = "", field: str | None = None) -> HttpError:
    body = {"error": {"code": status, "message": message or f"HTTP {status}", "status": "ERROR"}}
    if field:
        body["error"]["details"] = [{"fieldViolations": [{"field": field, "description": message}]}]
    resp = httplib2.Response({"status": status})
    return HttpError(resp, json.dumps(body).encode("utf-8"))


class _Req:
    def __init__(self, root, path, kw):
        self.root, self.path, self.kw = root, path, kw

    def execute(self):
        self.root._log.append(self.path)
        val = self.root._responses.get(self.path, _UNSET)
        if val is _UNSET:
            if self.path.endswith("insert"):
                self.root._edit_seq += 1
                return {"id": f"edit{self.root._edit_seq}"}
            return {}
        if callable(val) and not isinstance(val, (dict, list, HttpError)):
            val = val(self.kw)
        if isinstance(val, HttpError):
            raise val
        return val


class _Node:
    def __init__(self, root, path):
        self.root, self.path = root, path

    def __getattr__(self, name):
        return _Node(self.root, f"{self.path}.{name}")

    def __call__(self, **kw):
        return _Req(self.root, self.path, kw) if kw else self


class FakeSvc:
    def __init__(self, responses=None):
        self._responses = dict(responses or {})
        self._log: list[str] = []
        self._edit_seq = 0

    def paths(self):
        return list(self._log)

    def __getattr__(self, name):
        return _Node(self, name)


@pytest.fixture
def cfg(tmp_path):
    return DeployConfig(service_account_json="sa.json", db_path=str(tmp_path / "runs.db"),
                        backoff_cap_s=0, max_retries=3)


DETAILS = AppDetails(contact_email="dev@acme.com", contact_website="https://acme.com",
                     default_language="en-US")


def make_spec(title="Habits: Streak Tracker", track="internal", aab_path=None, images=None,
              **release_kw) -> DeploymentSpec:
    release = {"version_codes": [42], "status": "completed",
               "release_notes": {"en-US": "First internal build."}, **release_kw}
    return DeploymentSpec(
        package_name="com.acme.habits",
        aab_path=aab_path,
        details=DETAILS,
        listings={"en-US": Listing(locale="en-US", title=title,
                                   short_description="Track habits offline.",
                                   full_description="A fast, private, offline habit tracker.")},
        images=images or {},
        track=TrackSpec(track=track, release=Release(**release)),
        data_safety=DataSafety(safety_labels_csv="data_type,collected\nApp interactions,TRUE\n"),
    )


@pytest.fixture
def spec():
    return make_spec()
