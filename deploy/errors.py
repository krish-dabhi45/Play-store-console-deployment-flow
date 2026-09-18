"""Error taxonomy: classify a store exception into exactly one class (PRD §12)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum

try:
    from googleapiclient.errors import HttpError
except ImportError:  # pragma: no cover
    HttpError = None  # type: ignore[assignment,misc]

try:
    # RefreshError (bad/deleted/unauthorized SA key) and its siblings live here;
    # they are raised at token-refresh time, before any HttpError can be formed.
    from google.auth.exceptions import GoogleAuthError
except ImportError:  # pragma: no cover
    GoogleAuthError = None  # type: ignore[assignment,misc]

TRANSIENT_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


class ErrorClass(str, Enum):
    TRANSIENT = "TRANSIENT"
    DATA_REJECTED = "DATA_REJECTED"
    AUTH = "AUTH"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    NOVEL = "NOVEL"


@dataclass
class ClassifiedError:
    error_class: ErrorClass
    http_status: int | None
    field: str | None
    google_reason: str | None
    raw_detail: str | None
    message: str


def _extract_detail(exc: "HttpError") -> tuple[str | None, str | None, str | None]:
    """Pull (field, reason, raw_json) out of Google's structured error body."""
    field_name = None
    reason = None
    raw = None
    try:
        body = json.loads(exc.content.decode("utf-8"))
        raw = json.dumps(body.get("error", body))
        err = body.get("error", {})
        reason = err.get("message") or err.get("status")
        details = err.get("details") or []
        for d in details:
            violations = d.get("fieldViolations") or d.get("violations") or []
            if violations:
                field_name = violations[0].get("field")
                reason = violations[0].get("description", reason)
                break
    except Exception:
        pass
    return field_name, reason, raw


def is_transient(exc: BaseException) -> bool:
    return classify(exc).error_class == ErrorClass.TRANSIENT


def classify(exc: BaseException) -> ClassifiedError:
    """Map an HttpError (or network exception) to exactly one ErrorClass (PRD §12)."""
    if HttpError is not None and isinstance(exc, HttpError):
        status = exc.resp.status if exc.resp is not None else None
        field_name, reason, raw = _extract_detail(exc)
        if status in TRANSIENT_STATUSES:
            error_class = ErrorClass.TRANSIENT
        elif status == 400:
            error_class = ErrorClass.DATA_REJECTED
        elif status in (401, 403):
            error_class = ErrorClass.AUTH
        elif status == 404:
            error_class = ErrorClass.NOT_FOUND
        elif status == 409:
            error_class = ErrorClass.CONFLICT
        else:
            error_class = ErrorClass.NOVEL
        return ClassifiedError(error_class, status, field_name, reason, raw, str(exc))

    # service-account credential failures (RefreshError: key deleted, account
    # not found, clock skew) surface as GoogleAuthError, not HttpError.
    if GoogleAuthError is not None and isinstance(exc, GoogleAuthError):
        return ClassifiedError(ErrorClass.AUTH, None, None, None, None, str(exc))

    # network-level exceptions (timeouts, connection errors) are transient
    import socket
    if isinstance(exc, (TimeoutError, ConnectionError, socket.timeout)):
        return ClassifiedError(ErrorClass.TRANSIENT, None, None, None, None, str(exc))

    return ClassifiedError(ErrorClass.NOVEL, None, None, None, None, str(exc))


@dataclass
class LedgerEntry:
    run_id: str
    error_class: ErrorClass
    http_status: int | None
    field: str | None
    google_reason: str | None
    raw_detail: str | None
    op_key: str | None
    id: int | None = None
    ts: str = field(default="")
