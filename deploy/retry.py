"""Deterministic retry/backoff for transient store errors (PRD §12)."""
from __future__ import annotations

from typing import Callable, TypeVar

from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from .errors import is_transient

T = TypeVar("T")


def make_retrying(max_retries: int, backoff_cap_s: float):
    return retry(
        wait=wait_exponential(multiplier=1, max=backoff_cap_s),
        stop=stop_after_attempt(max_retries),
        retry=retry_if_exception(is_transient),
        reraise=True,
    )


def with_retry(fn: Callable[[], T], max_retries: int, backoff_cap_s: float) -> T:
    """Call fn(), retrying with exponential backoff only on TRANSIENT errors."""
    return make_retrying(max_retries, backoff_cap_s)(fn)()
