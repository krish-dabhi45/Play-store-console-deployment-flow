"""Deterministic retry/backoff for transient store errors (PRD §12)."""
from __future__ import annotations

import time
from typing import Callable, TypeVar

from .errors import is_transient

T = TypeVar("T")


def with_retry(fn: Callable[[], T], max_retries: int, backoff_cap_s: float,
               sleep=time.sleep) -> T:
    """Call fn(), retrying ONLY on transient errors (errors.is_transient).

    `max_retries` counts total attempts, not extra ones. Backoff before attempt n
    is 2**(n-1) seconds — 1, 2, 4, 8 … — capped at `backoff_cap_s`. The last
    attempt's exception propagates unchanged; a non-transient error propagates
    immediately, without a second call."""
    for attempt in range(1, max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt == max_retries or not is_transient(exc):
                raise
            sleep(min(2 ** (attempt - 1), backoff_cap_s))
    raise AssertionError("unreachable: max_retries must be >= 1")
