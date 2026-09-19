"""Every row of the PRD §12 error table."""
import socket

import pytest

from deploy.errors import ErrorClass, classify
from deploy.retry import with_retry

from .conftest import http_error


@pytest.mark.parametrize("status,expected", [
    (408, ErrorClass.TRANSIENT), (429, ErrorClass.TRANSIENT), (500, ErrorClass.TRANSIENT),
    (502, ErrorClass.TRANSIENT), (503, ErrorClass.TRANSIENT), (504, ErrorClass.TRANSIENT),
    (400, ErrorClass.DATA_REJECTED),
    (401, ErrorClass.AUTH), (403, ErrorClass.AUTH),
    (404, ErrorClass.NOT_FOUND),
    (409, ErrorClass.CONFLICT),
    (418, ErrorClass.NOVEL), (451, ErrorClass.NOVEL),
])
def test_http_status_classes(status, expected):
    assert classify(http_error(status)).error_class == expected


def test_network_errors_are_transient():
    assert classify(TimeoutError()).error_class == ErrorClass.TRANSIENT
    assert classify(ConnectionError()).error_class == ErrorClass.TRANSIENT
    assert classify(socket.timeout()).error_class == ErrorClass.TRANSIENT


def test_unknown_exception_is_novel():
    assert classify(ValueError("boom")).error_class == ErrorClass.NOVEL


def test_service_account_refresh_error_is_auth():
    # A bad/deleted/unauthorized SA key fails at token refresh with a
    # GoogleAuthError (RefreshError), never an HttpError. It must classify as
    # AUTH so plan/deploy report it and exit 3, not crash as NOVEL.
    from google.auth.exceptions import RefreshError
    exc = RefreshError("invalid_grant: Invalid grant: account not found")
    assert classify(exc).error_class == ErrorClass.AUTH


def test_google_field_detail_is_extracted():
    c = classify(http_error(400, "title too long", field="listing.title"))
    assert c.error_class == ErrorClass.DATA_REJECTED
    assert c.field == "listing.title"
    assert "title too long" in c.google_reason
    assert c.raw_detail and "fieldViolations" in c.raw_detail


def test_retry_retries_transient_then_succeeds():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise http_error(503)
        return "ok"

    assert with_retry(flaky, max_retries=5, backoff_cap_s=0) == "ok"
    assert calls["n"] == 3


def test_retry_never_retries_data_errors():
    calls = {"n": 0}

    def bad():
        calls["n"] += 1
        raise http_error(400, "nope")

    with pytest.raises(Exception):
        with_retry(bad, max_retries=5, backoff_cap_s=0)
    assert calls["n"] == 1


def test_credential_file_failures_are_AUTH():
    """CredentialError is raised before any token refresh, so nothing google-shaped
    exists to classify; it must still land in AUTH, not NOVEL."""
    from deploy.errors import CredentialError

    assert classify(CredentialError("no such key file")).error_class == ErrorClass.AUTH


def test_credentials_missing_file_raises_credential_error(tmp_path):
    from deploy.errors import CredentialError
    from deploy.executor.auth import load_credentials

    with pytest.raises(CredentialError):
        load_credentials(str(tmp_path / "absent.json"))
    with pytest.raises(CredentialError):
        load_credentials("")
    with pytest.raises(CredentialError):       # a directory, not a file
        load_credentials(str(tmp_path))
