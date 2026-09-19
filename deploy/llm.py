"""NVIDIA NIM client (OpenAI-compatible chat completions), self-contained.

Streams the completion, keeps `delta.content`, and drops a reasoning model's
`delta.reasoning_content` (read off the socket to keep the connection alive,
never returned). Retries 429 (honouring Retry-After), 5xx, and transport errors
with exponential backoff.

Rate limit: the NVIDIA hosted endpoint allows up to 40 requests/minute, so the
client spaces its own requests at least 60/`rpm` seconds apart (a proactive cap,
in addition to honouring a 429's Retry-After). Every HTTP attempt — including
retries — passes through the limiter, so a burst across locales cannot exceed it.

Waiting for the answer: a reasoning model can think for minutes before the first
token. Pass `request_timeout=0` (LLM_REQUEST_TIMEOUT=0) to disable the read
timeout entirely and wait until the answer is given; the connect timeout stays
finite so an unreachable endpoint still fails fast.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx

log = logging.getLogger(__name__)

_SERVER_ERRORS = frozenset({500, 502, 503, 504})


class NvidiaError(RuntimeError):
    pass


class TokenBudgetExceeded(NvidiaError):
    """finish_reason=length: the model spent its whole max_tokens budget (a
    reasoning model burns it on dropped reasoning_content first) before the answer
    was complete. Carries how many answer characters did survive, so generate()
    can raise the cap and retry instead of aborting a minutes-long call."""

    def __init__(self, chars: int, message: str):
        super().__init__(message)
        self.chars = chars


class _RateLimiter:
    """Spaces requests at least `min_interval` seconds apart across all callers of
    one client (manufacture fans out over locales concurrently). The first request
    goes immediately; each later one waits until the slot frees.

    `clock` and `sleep` are injectable so the time logic is deterministic in tests:
    a fake sleep that advances a fake clock reproduces exactly what real time does
    (sleeping N seconds moves the clock N seconds), without the wall-clock wait."""

    def __init__(self, rpm: float, sleep, clock):
        self._min_interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self._sleep = sleep
        self._clock = clock
        self._lock = asyncio.Lock()
        self._next_at = 0.0

    async def acquire(self) -> None:
        if self._min_interval <= 0:
            return
        async with self._lock:
            now = self._clock()
            wait = self._next_at - now
            if wait > 0:
                log.info("nvidia rate limit: waiting %.2fs before the next request", wait)
                await self._sleep(wait)
                now = self._clock()
            self._next_at = max(now, self._next_at) + self._min_interval


class NvidiaClient:
    def __init__(self, api_key: str, base_url: str, model: str, *, temperature: float = 0.7,
                 request_timeout: float = 180.0, max_retries: int = 4, max_tokens: int | None = None,
                 rpm: float = 40, retry_backoff_seconds: float = 2.0,
                 retry_backoff_cap_seconds: float = 30.0,
                 max_token_ceiling: int = 131072, max_token_escalations: int = 2,
                 transport: httpx.BaseTransport | None = None, sleep=asyncio.sleep,
                 clock=None):
        self._api_key = api_key
        self._model = model
        self._temperature = temperature
        self._max_retries = max_retries
        self._max_tokens = max_tokens
        self._max_token_ceiling = max_token_ceiling
        self._max_token_escalations = max_token_escalations
        self._retry_backoff = retry_backoff_seconds
        self._retry_backoff_cap = retry_backoff_cap_seconds
        self._sleep = sleep
        clock = clock or (lambda: asyncio.get_running_loop().time())
        self._rate = _RateLimiter(rpm, sleep, clock)
        base = base_url.rstrip("/")
        self._url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        # A reasoning model thinks for minutes before the first token, so a finite
        # read timeout aborts every attempt. <= 0 disables read/write/pool waits;
        # connect stays finite so an unreachable endpoint still fails fast.
        rw = None if request_timeout <= 0 else request_timeout
        self._http = httpx.AsyncClient(transport=transport,
                                       timeout=httpx.Timeout(connect=15.0, read=rw, write=rw, pool=rw))

    async def aclose(self) -> None:
        await self._http.aclose()

    async def generate(self, system_prompt: str, user_prompt: str,
                       repair_feedback: str | None = None, temperature: float | None = None) -> str:
        if repair_feedback:
            user_prompt = f"{user_prompt}\n\nYour previous output was rejected: {repair_feedback}. Fix it."
        body = {
            "model": self._model,
            "messages": [{"role": "system", "content": system_prompt},
                         {"role": "user", "content": user_prompt}],
            "temperature": self._temperature if temperature is None else temperature,
            "stream": True,
        }
        # A reasoning model spends output tokens on reasoning_content (which we drop)
        # before the answer, so too small a cap truncates with few or zero answer
        # chars. When a cap is set we self-heal: raise it and retry, up to a ceiling,
        # rather than aborting a minutes-long call and making a human re-run it. When
        # no cap is set there is no number to raise, so the truncation stands.
        max_tokens = self._max_tokens
        escalations = 0
        while True:
            if max_tokens is not None:
                body["max_tokens"] = max_tokens
            try:
                return await self._run_attempts(body)
            except TokenBudgetExceeded as e:
                if (max_tokens is None or escalations >= self._max_token_escalations
                        or max_tokens >= self._max_token_ceiling):
                    raise
                raised = min(max_tokens * 2, self._max_token_ceiling)
                log.warning("nvidia truncated after %d answer chars at max_tokens=%d; "
                            "raising to %d and retrying (%d/%d)", e.chars, max_tokens, raised,
                            escalations + 1, self._max_token_escalations)
                max_tokens = raised
                escalations += 1

    async def _run_attempts(self, body: dict) -> str:
        """One completion, with the network-level retries (429 / 5xx / transport).
        Returns the assembled content, or raises — a TokenBudgetExceeded from the
        stream propagates out unretried, so generate() can raise the cap instead."""
        last_exc: Exception | None = None
        backoff = self._retry_backoff
        for attempt in range(1, self._max_retries + 1):
            await self._rate.acquire()   # every HTTP attempt counts toward 40 RPM
            start = time.monotonic()
            try:
                async with self._http.stream(
                    "POST", self._url, json=body,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                ) as r:
                    if r.status_code == 429:
                        await r.aclose()
                        retry_after = r.headers.get("Retry-After")
                        last_exc = NvidiaError("429 rate limited")
                        wait = float(retry_after) if retry_after else backoff
                        log.warning("nvidia 429, attempt %d/%d, waiting %.1fs", attempt,
                                    self._max_retries, wait)
                        if attempt < self._max_retries:
                            await self._sleep(wait)
                            backoff = min(backoff * 2, self._retry_backoff_cap)
                        continue
                    if r.status_code in _SERVER_ERRORS:
                        text = (await r.aread())[:200]
                        last_exc = NvidiaError(f"NVIDIA {r.status_code}: {text!r}")
                        log.warning("nvidia %d, attempt %d/%d", r.status_code, attempt, self._max_retries)
                        if attempt < self._max_retries:
                            await self._sleep(backoff)
                            backoff = min(backoff * 2, self._retry_backoff_cap)
                        continue
                    if r.status_code >= 400:
                        text = (await r.aread())[:200]
                        raise NvidiaError(f"NVIDIA {r.status_code}: {text!r}")
                    content = await self._collect_stream(r)
                    log.info("nvidia ok, attempt %d/%d (%.1fs)", attempt, self._max_retries,
                             time.monotonic() - start)
                    return content
            except (httpx.UnsupportedProtocol, httpx.InvalidURL) as e:
                raise NvidiaError(
                    "NVIDIA_BASE_URL is not a usable endpoint URL (missing http:// or https://), "
                    "so no request was sent. Fix NVIDIA_BASE_URL.") from e
            except httpx.TransportError as e:
                last_exc = e
                log.warning("nvidia transport error, attempt %d/%d: %r", attempt, self._max_retries, e)
                if attempt < self._max_retries:
                    await self._sleep(backoff)
                    backoff = min(backoff * 2, self._retry_backoff_cap)
                continue
        raise NvidiaError(f"exhausted {self._max_retries} attempts: {last_exc!r}") from last_exc

    @staticmethod
    async def _collect_stream(r: httpx.Response) -> str:
        """Reassemble an OpenAI-compatible SSE stream (`data: {...}` lines,
        terminated by `data: [DONE]`). Keeps `delta.content`; a reasoning model's
        `delta.reasoning_content` is read and dropped, never returned.

        `finish_reason: length` means the model hit its output-token limit, so the
        answer is cut off mid-JSON. That is reported here: otherwise it reaches the
        repair loop as "output was not valid JSON", which re-asks for the same
        too-long answer until the attempts run out."""
        chunks: list[str] = []
        finish_reason = None
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if payload == "[DONE]":
                break
            try:
                choices = json.loads(payload)["choices"]
            except (json.JSONDecodeError, KeyError) as e:
                raise NvidiaError(f"unexpected stream chunk shape: {payload[:200]}") from e
            if not choices:
                continue  # terminal usage chunk carries "choices": []
            finish_reason = choices[0].get("finish_reason") or finish_reason
            piece = choices[0].get("delta", {}).get("content")
            if piece:
                chunks.append(piece)
        text = "".join(chunks).strip()
        if finish_reason == "length":
            raise TokenBudgetExceeded(
                len(text),
                f"the model stopped at its output-token limit (finish_reason=length) after "
                f"{len(text)} characters, so the answer is truncated. Raise LLM_MAX_TOKENS "
                f"(a full listing needs room for a 4000-character description).")
        if not text:
            raise NvidiaError("empty streamed completion")
        return text
