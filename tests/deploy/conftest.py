"""Shared fixtures + a fake androidpublisher service.

FakeSvc mimics the discovery-built client's call shape —
svc.edits().listings().update(packageName=…, editId=…, body=…).execute() — and
records the dotted method path of every .execute(). Responses are keyed by that
path; a value may be a plain result, an HttpError to raise, or a callable(kw)
so a test can fail a step once and succeed on retry.
"""
import json

import httplib2
import pytest
from googleapiclient.errors import HttpError

from deploy.config import DeployConfig
from deploy.manufacture import render_data_safety_csv
from deploy.spec import (AppDetails, DataCollectionFact, DataSafety, DeploymentSpec, Listing,
                         Release, TrackSpec)

_UNSET = object()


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
    facts = [DataCollectionFact(data_type="App interactions", collected=True, shared=False,
                                purpose=["Analytics"], optional=False)]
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
        data_safety=DataSafety(safety_labels_csv=render_data_safety_csv(facts)),
    )


@pytest.fixture
def spec():
    return make_spec()
