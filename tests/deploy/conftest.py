import json

import httplib2
import pytest
from googleapiclient.errors import HttpError

from deploy.config import DeployConfig
from deploy.manufacture import render_data_safety_csv
from deploy.spec import (AppDetails, DataCollectionFact, DataSafety, DeploymentSpec, Listing,
                         Release, TrackSpec)


def http_error(status: int, message: str = "boom", field: str | None = None) -> HttpError:
    err = {"code": status, "message": message}
    if field:
        err["details"] = [{"fieldViolations": [{"field": field, "description": message}]}]
    return HttpError(httplib2.Response({"status": status}), json.dumps({"error": err}).encode())


class FakeSvc:
    """Stands in for the discovery-built androidpublisher service.
    `responses` maps a call path ("edits.listings.update") to a value, an
    Exception to raise, or a callable(kwargs) returning either."""

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls: list[tuple[str, dict]] = []
        self._edits = 0

    def paths(self) -> list[str]:
        return [p for p, _ in self.calls]

    def __getattr__(self, name):
        return _Node(self, (name,))


class _Node:
    def __init__(self, root, path):
        self.root, self.path = root, path

    def __getattr__(self, name):
        return _Node(self.root, self.path + (name,))

    def __call__(self, **kw):
        return _Req(self.root, ".".join(self.path), kw) if kw else self


class _Req:
    def __init__(self, root, path, kw):
        self.root, self.path, self.kw = root, path, kw

    def execute(self):
        self.root.calls.append((self.path, self.kw))
        if self.path == "edits.insert" and self.path not in self.root.responses:
            self.root._edits += 1
            return {"id": f"edit{self.root._edits}"}
        r = self.root.responses.get(self.path, {})
        if callable(r) and not isinstance(r, Exception):
            r = r(self.kw)
        if isinstance(r, Exception):
            raise r
        return r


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
