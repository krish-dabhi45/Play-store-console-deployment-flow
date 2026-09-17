"""Every row of the PRD §12 error table."""
import pytest

from deploy.errors import ErrorClass, classify
from deploy.retry import with_retry

from .conftest import http_error


@pytest.mark.parametrize("status,expected", [
    *[(s, ErrorClass.TRANSIENT) for s in (408, 429, 500, 502, 503, 504)],
    (400, ErrorClass.DATA_REJECTED),
    (401, ErrorClass.AUTH), (403, ErrorClass.AUTH),
    (404, ErrorClass.NOT_FOUND),
    (409, ErrorClass.CONFLICT),
    (418, ErrorClass.NOVEL),
])
def test_http_status_classes(status, expected):
    assert classify(http_error(status)).error_class == expected


def test_network_errors_are_transient():
    assert classify(TimeoutError()).error_class == ErrorClass.TRANSIENT
    assert classify(ConnectionResetError()).error_class == ErrorClass.TRANSIENT


def test_unknown_exception_is_novel():
    assert classify(ValueError("?")).error_class == ErrorClass.NOVEL


def test_google_field_detail_is_extracted():
    c = classify(http_error(400, "Title too long", field="listings.title"))
    assert (c.field, c.google_reason, c.http_status) == ("listings.title", "Title too long", 400)
    assert "fieldViolations" in c.raw_detail


def test_retry_retries_transient_then_succeeds():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise http_error(503)
        return "ok"

    assert with_retry(flaky, max_retries=5, backoff_cap_s=0) == "ok"
    assert len(calls) == 3


def test_retry_never_retries_data_errors():
    calls = []

    def bad():
        calls.append(1)
        raise http_error(400)

    with pytest.raises(Exception):
        with_retry(bad, max_retries=5, backoff_cap_s=0)
    assert len(calls) == 1
