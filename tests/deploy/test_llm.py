"""deploy/llm.py — the REAL NvidiaClient driven over an httpx MockTransport.

No network, no API key: the transport answers in-process, so the request the
client builds (URL, headers, body), the SSE reassembly, and every retry branch
are asserted against the client's own code. The last test runs manufacture end to
end on this same real client, so llm.py + listing_text.py + manufacture.py are
exercised together — that path is otherwise only ever run with a scripted fake.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from deploy.llm import NvidiaClient, NvidiaError
from tests.deploy.conftest import _aab_bytes
from tests.deploy.test_manufacture import EXAMPLE as EXAMPLE_PATH

_AAB = _aab_bytes()


def sse(*chunks: dict, done: bool = True) -> bytes:
    """An OpenAI-compatible stream body: one `data: {json}` line per chunk."""
    lines = [f"data: {json.dumps(c)}" for c in chunks]
    if done:
        lines.append("data: [DONE]")
    return ("\n\n".join(lines) + "\n\n").encode()


def content(text: str) -> dict:
    return {"choices": [{"delta": {"content": text}}]}


def client(handler, **kw) -> NvidiaClient:
    """A client whose only outside contact is `handler`, and whose sleeps are
    recorded instead of slept (kw['sleep'] is set by the caller when it cares)."""
    kw.setdefault("sleep", _never_sleep)
    kw.setdefault("rpm", 0)          # rate limiting off unless a test asks for it
    return NvidiaClient("test-key", "https://nim.test/v1", "vendor/model-1",
                        transport=httpx.MockTransport(handler), **kw)


async def _never_sleep(seconds):          # a test that sleeps for real is a bug
    raise AssertionError(f"unexpected sleep({seconds})")


def run(coro):
    return asyncio.run(coro)


def generate(c: NvidiaClient, *args, **kw) -> str:
    async def go():
        try:
            return await c.generate(*args, **kw)
        finally:
            await c.aclose()
    return run(go())


# ------------------------------------------------------------------ happy path

def test_streams_content_and_drops_reasoning_content():
    body = sse(
        {"choices": [{"delta": {"reasoning_content": "let me think..."}}]},
        content('{"title": "Rel'),
        {"choices": []},                                   # terminal usage chunk
        content('ay"}'),
        {"choices": [{"delta": {"content": None, "finish_reason": "stop"}}]},
    )
    out = generate(client(lambda r: httpx.Response(200, content=body)), "sys", "user")
    assert out == '{"title": "Relay"}'                     # reasoning never returned


def test_request_url_headers_and_body():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=sse(content("ok")))

    generate(client(handler), "SYSTEM", "USER")
    assert seen["url"] == "https://nim.test/v1/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    assert seen["body"] == {
        "model": "vendor/model-1",
        "messages": [{"role": "system", "content": "SYSTEM"},
                     {"role": "user", "content": "USER"}],
        "temperature": 0.7,
        "stream": True,
    }                                                      # no max_tokens when unset


@pytest.mark.parametrize("base,expected", [
    ("https://nim.test/v1", "https://nim.test/v1/chat/completions"),
    ("https://nim.test/v1/", "https://nim.test/v1/chat/completions"),
    ("https://nim.test/v1/chat/completions", "https://nim.test/v1/chat/completions"),
])
def test_base_url_normalised_without_duplicating_the_path(base, expected):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, content=sse(content("ok")))

    c = NvidiaClient("k", base, "m", transport=httpx.MockTransport(handler), sleep=_never_sleep)
    generate(c, "s", "u")
    assert seen["url"] == expected


def test_temperature_override_and_max_tokens():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=sse(content("ok")))

    generate(client(handler, max_tokens=256), "s", "u", temperature=0.1)
    assert seen["body"]["temperature"] == 0.1 and seen["body"]["max_tokens"] == 256


def test_repair_feedback_is_appended_to_the_user_prompt():
    seen = {}

    def handler(request):
        seen["messages"] = json.loads(request.content)["messages"]
        return httpx.Response(200, content=sse(content("ok")))

    generate(client(handler), "sys", "write a listing", "title too long: 36 > 30")
    user = seen["messages"][1]["content"]
    assert user.startswith("write a listing")
    assert "title too long: 36 > 30" in user and "rejected" in user
    assert seen["messages"][0]["content"] == "sys"         # system prompt untouched


# ------------------------------------------------------------------ retries

def test_429_honours_retry_after_then_succeeds():
    slept, calls = [], []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "7"}, content=b"slow down")
        return httpx.Response(200, content=sse(content("second try")))

    c = client(handler, sleep=lambda s: _record(slept, s))
    assert generate(c, "s", "u") == "second try"
    assert slept == [7.0] and len(calls) == 2


def test_429_without_retry_after_uses_the_backoff():
    slept = []

    def handler(request):
        return httpx.Response(429, content=b"") if len(slept) < 1 else httpx.Response(
            200, content=sse(content("ok")))

    c = client(handler, retry_backoff_seconds=1.5, sleep=lambda s: _record(slept, s))
    assert generate(c, "s", "u") == "ok"
    assert slept == [1.5]


def test_5xx_backoff_doubles_and_is_capped_then_succeeds():
    slept, calls = [], []

    def handler(request):
        calls.append(1)
        if len(calls) <= 3:
            return httpx.Response(503, content=b"upstream busy")
        return httpx.Response(200, content=sse(content("finally")))

    c = client(handler, retry_backoff_seconds=1.0, retry_backoff_cap_seconds=3.0,
               sleep=lambda s: _record(slept, s))
    assert generate(c, "s", "u") == "finally"
    assert slept == [1.0, 2.0, 3.0]                        # doubled, then capped


def test_4xx_raises_at_once_and_sends_one_request():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(400, content=b'{"error":"bad model"}')

    with pytest.raises(NvidiaError, match=r"NVIDIA 400.*bad model"):
        generate(client(handler), "s", "u")
    assert len(calls) == 1                                 # 4xx is never retried


def test_transport_errors_are_retried_then_exhausted_with_the_last_error():
    slept, calls = [], []

    def handler(request):
        calls.append(1)
        raise httpx.ConnectError("connection refused")

    c = client(handler, max_retries=3, retry_backoff_seconds=0.5,
               sleep=lambda s: _record(slept, s))
    with pytest.raises(NvidiaError, match=r"exhausted 3 attempts.*connection refused"):
        generate(c, "s", "u")
    assert len(calls) == 3 and slept == [0.5, 1.0]         # no sleep after the last try


def test_unusable_base_url_fails_before_any_request():
    """A base URL with no scheme. Uses the REAL transport on purpose: that is where
    httpx raises UnsupportedProtocol, which is the branch llm.py handles. The host
    is `.invalid`, a TLD that can never resolve, and httpx refuses the URL before
    opening a socket, so no request leaves the machine either way."""
    c = NvidiaClient("k", "nim.invalid/v1", "m", sleep=_never_sleep)
    with pytest.raises(NvidiaError, match="NVIDIA_BASE_URL is not a usable endpoint URL"):
        generate(c, "s", "u")


# ------------------------------------------------------------------ bad streams

def test_empty_completion_raises():
    body = sse({"choices": [{"delta": {"reasoning_content": "thought only"}}]})
    with pytest.raises(NvidiaError, match="empty streamed completion"):
        generate(client(lambda r: httpx.Response(200, content=body)), "s", "u")


def test_chunk_without_choices_raises_with_the_payload():
    body = b'data: {"error": {"message": "context length"}}\n\n'
    with pytest.raises(NvidiaError, match=r"unexpected stream chunk shape.*context length"):
        generate(client(lambda r: httpx.Response(200, content=body)), "s", "u")


def test_stream_that_stops_at_done_without_content_raises():
    with pytest.raises(NvidiaError, match="empty streamed completion"):
        generate(client(lambda r: httpx.Response(200, content=b"data: [DONE]\n\n")), "s", "u")


def test_non_data_lines_are_ignored():
    body = (b": keep-alive comment\n\n"
            b"event: message\n"
            + sse(content("value")))
    assert generate(client(lambda r: httpx.Response(200, content=body)), "s", "u") == "value"


def test_truncated_answer_is_named_not_left_as_invalid_json():
    """finish_reason=length means the model ran out of output tokens. Without this,
    the cut-off text reaches the repair loop as 'not valid JSON' and every retry
    asks for the same too-long answer again."""
    body = sse(content('{"title": "Relay", "description": "aaaa'),
               {"choices": [{"delta": {}, "finish_reason": "length"}]})
    with pytest.raises(NvidiaError, match=r"output-token limit.*truncated.*LLM_MAX_TOKENS"):
        generate(client(lambda r: httpx.Response(200, content=body)), "s", "u")


def test_finish_reason_stop_is_not_treated_as_truncation():
    body = sse(content('{"title": "Relay"}'),
               {"choices": [{"delta": {}, "finish_reason": "stop"}]})
    out = generate(client(lambda r: httpx.Response(200, content=body)), "s", "u")
    assert out == '{"title": "Relay"}'


def test_truncation_raises_the_token_cap_and_retries():
    """A capped reasoning model can truncate with few/zero answer chars (its budget
    went to dropped reasoning). generate() must double max_tokens and retry, not
    abort — so the run self-heals instead of a human re-running a minutes-long call."""
    seen = []
    cut = sse(content('{"title": "Relay'), {"choices": [{"delta": {}, "finish_reason": "length"}]})
    whole = sse(content('{"title": "Relay Habit Tracker"}'),
                {"choices": [{"delta": {}, "finish_reason": "stop"}]})

    def handler(request):
        seen.append(json.loads(request.content)["max_tokens"])
        return httpx.Response(200, content=cut if len(seen) == 1 else whole)

    out = generate(client(handler, max_tokens=100), "s", "u")
    assert out == '{"title": "Relay Habit Tracker"}'
    assert seen == [100, 200]          # doubled once, then the answer fit


def test_truncation_gives_up_after_the_escalation_budget():
    """When it keeps truncating, generate() escalates a bounded number of times and
    then raises the original, actionable message — it never loops forever."""
    seen = []
    cut = sse(content("aaaa"), {"choices": [{"delta": {}, "finish_reason": "length"}]})

    def handler(request):
        seen.append(json.loads(request.content)["max_tokens"])
        return httpx.Response(200, content=cut)

    with pytest.raises(NvidiaError, match=r"output-token limit.*LLM_MAX_TOKENS"):
        generate(client(handler, max_tokens=100, max_token_escalations=2), "s", "u")
    assert seen == [100, 200, 400]     # initial + 2 escalations, then it gives up


def test_no_token_cap_means_no_escalation_just_the_actionable_error():
    """With max_tokens unset there is no number to raise, so a truncation is
    reported once (one call) with the raise-LLM_MAX_TOKENS guidance."""
    seen = []
    cut = sse(content("aaaa"), {"choices": [{"delta": {}, "finish_reason": "length"}]})

    def handler(request):
        seen.append(json.loads(request.content).get("max_tokens"))
        return httpx.Response(200, content=cut)

    with pytest.raises(NvidiaError, match=r"output-token limit"):
        generate(client(handler), "s", "u")
    assert seen == [None]              # exactly one call, no escalation


def test_build_llm_client_maps_the_config_onto_the_client():
    from deploy.config import DeployConfig
    from deploy.manufacture import build_llm_client
    cfg = DeployConfig(nvidia_api_key="k-123", nvidia_model="vendor/m",
                       nvidia_base_url="https://nim.example/v1",
                       llm_temperature_content=0.3, llm_request_timeout=0, llm_max_tokens=4096,
                       llm_retry_backoff_seconds=0.5, llm_retry_backoff_cap_seconds=4)
    c = build_llm_client(cfg)
    try:
        assert c._url == "https://nim.example/v1/chat/completions"
        assert (c._api_key, c._model, c._temperature) == ("k-123", "vendor/m", 0.3)
        assert c._max_tokens == 4096 and c._http.timeout.read is None
        assert (c._retry_backoff, c._retry_backoff_cap) == (0.5, 4)
    finally:
        run(c.aclose())


def test_manufacture_cli_reports_an_llm_failure_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    """A bad key/model surfaces as NvidiaError inside a node; the CLI prints one
    MANUFACTURE HALT line and exits 2, writing nothing."""
    import deploy.cli as cli
    from deploy.config import DeployConfig
    from deploy.llm import NvidiaError as _NvidiaError

    aab = tmp_path / "app-release.aab"
    aab.write_bytes(_AAB)
    raw = json.loads(EXAMPLE_PATH.read_text())
    raw["release"]["aab_path"] = str(aab)
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps(raw))

    class Boom:
        async def generate(self, *a, **k):
            raise _NvidiaError("NVIDIA 401: b'{\"detail\":\"invalid api key\"}'")

        async def aclose(self):
            pass
    monkeypatch.setattr(cli, "load_config", lambda env: DeployConfig())
    monkeypatch.setattr("deploy.manufacture.build_llm_client", lambda cfg: Boom())
    out = tmp_path / "spec.json"
    code = cli.main(["manufacture", "--input", str(inp), "--out", str(out)])
    err = capsys.readouterr().err
    assert code == 2 and not out.exists()
    assert "MANUFACTURE HALT: LLM call failed: NVIDIA 401" in err and "invalid api key" in err


# ------------------------------------------------------------------ rate limit (40 RPM)

class FakeClock:
    """A monotonic clock whose only advance is the (fake) sleeps done against it —
    exactly what real time does, but instant and deterministic."""

    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def now(self):
        return self.t

    async def sleep(self, seconds):
        assert seconds >= 0, seconds
        self.slept.append(round(seconds, 6))
        self.t += seconds       # sleeping N seconds moves the clock N seconds


def rate_client(handler, rpm, clock):
    return NvidiaClient("k", "https://nim.test/v1", "m", rpm=rpm,
                        transport=httpx.MockTransport(handler),
                        sleep=clock.sleep, clock=clock.now)


def test_first_request_immediate_then_next_is_spaced_by_the_interval():
    """40 RPM = one request every 1.5s. First generate() sends at once (no sleep);
    the second waits the full interval."""
    ok = lambda r: httpx.Response(200, content=sse(content("ok")))
    clock = FakeClock()
    c = rate_client(ok, 40, clock)
    try:
        assert run(c.generate("s", "a")) == "ok"
        assert clock.slept == []                           # first is immediate
        assert run(c.generate("s", "b")) == "ok"
        assert clock.slept == [1.5]                        # 60 / 40
        assert run(c.generate("s", "c")) == "ok"
        assert clock.slept == [1.5, 1.5]                   # steady spacing
    finally:
        run(c.aclose())


def test_every_retry_attempt_counts_toward_the_rpm_cap():
    """Retries are real requests, so each one waits out the interval too. Two 503s
    then OK = three requests; the first is immediate, the next two are spaced."""
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, content=sse(content("ok"))) if len(calls) >= 3 \
            else httpx.Response(503, content=b"busy")

    clock = FakeClock()
    # retry backoff also uses this sleep; keep it 0 so only the 1.5s spacing shows
    c = NvidiaClient("k", "https://nim.test/v1", "m", rpm=40, retry_backoff_seconds=0.0,
                     retry_backoff_cap_seconds=0.0, transport=httpx.MockTransport(handler),
                     sleep=clock.sleep, clock=clock.now)
    try:
        assert run(c.generate("s", "u")) == "ok"
        assert len(calls) == 3
        assert [s for s in clock.slept if s > 0] == [1.5, 1.5]
    finally:
        run(c.aclose())


def test_rpm_zero_disables_the_limiter():
    clock = FakeClock()
    c = rate_client(lambda r: httpx.Response(200, content=sse(content("ok"))), 0, clock)
    try:
        assert run(c.generate("s", "u")) == "ok"
        assert run(c.generate("s", "u")) == "ok"
        assert clock.slept == []                           # no spacing sleep at all
    finally:
        run(c.aclose())


def test_limiter_serialises_concurrent_calls_across_locales():
    """manufacture fans out over locales with asyncio.gather on ONE client. With
    rpm=60 (1.0s apart), three concurrent generate() calls are serialised into three
    requests spaced by the interval, never fired all at once."""
    fired = []

    def handler(request):
        fired.append(json.loads(request.content)["messages"][1]["content"])
        return httpx.Response(200, content=sse(content("ok")))

    clock = FakeClock()

    async def go():
        c = rate_client(handler, 60, clock)
        try:
            await asyncio.gather(c.generate("s", "loc-A"), c.generate("s", "loc-B"),
                                 c.generate("s", "loc-C"))
        finally:
            await c.aclose()

    run(go())
    assert sorted(fired) == ["loc-A", "loc-B", "loc-C"]         # all three sent
    assert [s for s in clock.slept if s > 0] == [1.0, 1.0]      # two 1.0s gaps


def test_build_llm_client_passes_rpm_from_config():
    from deploy.config import DeployConfig
    from deploy.manufacture import build_llm_client
    c = build_llm_client(DeployConfig(nvidia_api_key="k", nvidia_model="m", nvidia_rpm=40))
    try:
        assert abs(c._rate._min_interval - 1.5) < 1e-9         # 60 / 40
    finally:
        run(c.aclose())


# ------------------------------------------------------------------ timeouts

def test_request_timeout_zero_disables_the_read_timeout_but_not_connect():
    c = client(lambda r: httpx.Response(200, content=sse(content("x"))), request_timeout=0)
    try:
        assert c._http.timeout.read is None and c._http.timeout.write is None
        assert c._http.timeout.connect == 15.0
    finally:
        run(c.aclose())


def test_finite_request_timeout_is_applied_to_read():
    c = client(lambda r: httpx.Response(200, content=sse(content("x"))), request_timeout=42.0)
    try:
        assert c._http.timeout.read == 42.0 and c._http.timeout.connect == 15.0
    finally:
        run(c.aclose())


# ------------------------------------------------------------------ with manufacture

def test_manufacture_runs_end_to_end_on_the_real_client(tmp_path):
    """The whole manufacture path on the real NvidiaClient: a first answer that
    breaks two rules, the repair loop feeding both back, then a good answer."""
    from deploy.config import DeployConfig
    from deploy.manufacture import manufacture
    from deploy.spec import PlayInput
    from tests.deploy.test_manufacture import DESCRIPTION, EXAMPLE, GOOD

    aab = tmp_path / "app-release.aab"
    aab.write_bytes(_AAB)
    raw = json.loads(EXAMPLE.read_text())
    raw["release"]["aab_path"] = str(aab)
    inp = PlayInput.model_validate(raw)

    bad = {**GOOD, "title": "Best Relay Habit Tracker For Streaks",
           "shortDescription": "A seamless way to keep streaks going through skips."}
    answers = [json.dumps(bad), json.dumps(GOOD)]
    prompts = []

    def handler(request: httpx.Request) -> httpx.Response:
        prompts.append(json.loads(request.content)["messages"][1]["content"])
        # split the answer over several chunks — the client must reassemble it
        text = answers[len(prompts) - 1]
        chunks = [content(text[i:i + 40]) for i in range(0, len(text), 40)]
        return httpx.Response(200, content=sse(*chunks))

    c = client(handler)
    try:
        spec = manufacture(DeployConfig(llm_max_attempts=3), inp, client=c)
    finally:
        run(c.aclose())

    assert len(prompts) == 2
    feedback = prompts[1]
    assert "listing.title" in feedback and "30" in feedback      # length rule
    assert "'Best'" in feedback                                   # Play promo rule
    assert "seamless" in feedback                                 # banned filler
    listing = spec.listings["en-US"]
    assert listing.title == GOOD["title"]
    assert listing.full_description == DESCRIPTION                # newlines survived
    assert spec.package_name == "bz.relay.app"


def _record(slept: list, seconds: float):
    slept.append(seconds)

    async def noop():
        return None
    return noop()
