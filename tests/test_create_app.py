"""Runnable checks for the pure logic — no browser, no network.

    python -m pytest    # or:    python tests/test_create_app.py
"""
from __future__ import annotations

import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playconsole.config import Config, ConfigError, _as_bool, load_config
from playconsole.create_app import app_id_from_url


def test_app_id_from_url():
    ok = ("https://play.google.com/console/u/0/developers/8647477073925347484"
          "/app/4972345678901234567/app-dashboard")
    assert app_id_from_url(ok) == "4972345678901234567"
    assert app_id_from_url("https://play.google.com/console/.../create-new-app") is None
    assert app_id_from_url("") is None
    assert app_id_from_url(None) is None


def test_as_bool():
    assert _as_bool(None, True) is True
    assert _as_bool(None, False) is False
    for t in ("1", "true", "TRUE", "yes", "on"):
        assert _as_bool(t, False) is True
    for f in ("0", "false", "no", "off", ""):
        assert _as_bool(f, True) is False


def test_developer_id_validation():
    ok = Config(developer_id="8647477073925347484")
    assert ok.developer_id == "8647477073925347484"
    for bad in ("", "not-a-number", "12ab34"):
        try:
            Config(developer_id=bad)
        except Exception:
            continue
        raise AssertionError(f"{bad!r} should have been rejected")


def test_missing_developer_id_gives_clean_config_error():
    """A bare run with no PLAY_DEVELOPER_ID must raise ConfigError with the
    operator message — never leak pydantic's 'field required' + a stack trace."""
    import pytest

    from playconsole.config import ConfigError

    with pytest.raises(ConfigError, match="PLAY_DEVELOPER_ID"):
        load_config(env_path="/nonexistent/.env")


def test_cdp_config():
    cfg = Config(developer_id="1", cdp_port=9222)
    assert cfg.cdp_host == "127.0.0.1"                       # Chrome binds the debug port here
    assert Config(developer_id="1", cdp_port="9222").cdp_port == 9222  # pydantic coerces the .env string
    # relay-based connection knobs exist:
    assert cfg.cdp_autolaunch is True and cfg.relay_port == 9223
    # the create flow reads these, so they must exist (quota_guard + language default):
    assert cfg.default_language == "en-US" and cfg.quota_cooldown == 900.0
    # genuinely-removed knobs from the old form/launch path:
    for gone in ("headless", "attach_mode"):
        assert not hasattr(cfg, gone), f"{gone} should not exist on the current Config"


def test_json_version_closed_port():
    from playconsole.cdp import json_version
    # A port nothing is on → None, fast, no exception.
    assert json_version("127.0.0.1", 1, timeout=0.2) is None


def test_json_version_none_when_endpoint_404s():
    import http.server
    import threading
    from playconsole.cdp import json_version

    class NotFound(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), NotFound)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert json_version("127.0.0.1", srv.server_address[1]) is None
    finally:
        srv.shutdown()


def test_discover_cdp_endpoints():
    import tempfile
    from playconsole.cdp import discover_cdp_endpoints as _discover_cdp_endpoints
    d = tempfile.mkdtemp()
    # Chrome's DevToolsActivePort: first line is the port, second the ws path.
    with open(os.path.join(d, "DevToolsActivePort"), "w") as f:
        f.write("54321\n/devtools/browser/abc123\n")
    cfg = Config(developer_id="1", cdp_port=9222, chrome_profile_dir=d)
    assert (54321, "/devtools/browser/abc123") in _discover_cdp_endpoints(cfg)
    # A dir with no file yields nothing from that dir.
    empty = tempfile.mkdtemp()
    cfg2 = Config(developer_id="1", cdp_port=9222, chrome_profile_dir=empty)
    assert 54321 not in [p for p, _ in _discover_cdp_endpoints(cfg2)]


def test_build_body_app_free():
    from playconsole.create_app import build_body
    cfg = Config(developer_id="8068751055397324661")
    body = build_body(cfg, app_name="sample.testing app", language="en-GB",
                      package="testing.sample.app")
    # Exactly the shape captured from a real App + Free + all-declarations create.
    assert body == {"1": {"1": "8068751055397324661"}, "2": "sample.testing app",
                    "3": "en-GB", "4": 1, "5": False, "6": True, "7": True,
                    "9": {"1": True}, "11": "testing.sample.app"}


def test_build_body_requires_valid_package():
    from playconsole.create_app import build_body, PlayConsoleError
    cfg = Config(developer_id="1")
    for bad in (None, "", "   ", "app", "com..app", "1com.app", "com.my-app", "com.app."):
        try:
            build_body(cfg, app_name="x", language="en-US", package=bad)
        except PlayConsoleError as e:
            assert "package" in str(e)
        else:
            raise AssertionError(f"package {bad!r} should have been refused")
    body = build_body(cfg, app_name="x", language="en-US", package=" com.a_b.C1 ")
    assert body["11"] == "com.a_b.C1"


def test_direct_refuses_missing_package_before_quota_or_chrome():
    # No package → refused before the cooldown guard or any CDP connect: a recorded
    # 429 must NOT be what surfaces, and cdp_port points nowhere.
    import asyncio
    import tempfile
    from playconsole import quota_guard
    from playconsole.create_app import create_app_direct, PlayConsoleError, QuotaCooldown
    with tempfile.TemporaryDirectory() as d:
        cfg = Config(developer_id="1", cdp_port=9,
                     create_history_file=os.path.join(d, "hist.json"))
        quota_guard.record(cfg, "429")
        try:
            asyncio.run(create_app_direct(cfg, app_name="x", force=True))
        except QuotaCooldown:
            raise AssertionError("package check must run before the cooldown guard")
        except PlayConsoleError as e:
            assert "package name is required" in str(e)
        else:
            raise AssertionError("a missing package must be refused")
        # cfg.package_name is used when the argument is omitted: now the guard fires.
        cfg2 = cfg.model_copy(update={"package_name": "com.example.app"})
        try:
            asyncio.run(create_app_direct(cfg2, app_name="x"))
        except QuotaCooldown:
            pass
        else:
            raise AssertionError("with PLAY_APP_PACKAGE set, the cooldown guard should fire")


def test_result_app_id_success_needs_all_steps():
    from playconsole.create_app import _result_app_id
    out = {"ok": True, "appId": "497",
           "steps": [{"name": "createAppV2", "status": 200, "ok": True, "body": "{}"},
                     {"name": "appSigning", "status": 200, "ok": True, "body": "{}"},
                     {"name": "appIntegrity", "status": 200, "ok": True, "body": "{}"},
                     {"name": "ready", "status": 200, "ok": True, "body": "{}"}]}
    assert _result_app_id(out) == "497"


def test_result_app_id_not_ready_is_incomplete_and_keeps_id():
    # The mirror-testing-app failure: created + set up, but GET apps/<id>/setup → 400.
    from playconsole.create_app import _result_app_id, SetupIncomplete
    ok = lambda n: {"name": n, "status": 200, "ok": True, "body": "{}"}
    bad = {"name": "ready", "status": 400, "ok": False,
           "body": '{"1":3,"2":"Request contains an invalid argument."}'}
    for steps in ([ok("createAppV2"), ok("appSigning"), ok("appIntegrity"), bad],
                  [ok("createAppV2"), ok("appSigning"), ok("appIntegrity")]):
        try:
            _result_app_id({"ok": False, "appId": "497", "steps": steps})
        except SetupIncomplete as e:
            assert e.app_id == "497" and "apps/497/setup" in str(e)
        else:
            raise AssertionError("an app whose dashboard does not load is not ready")


def test_create_js_polls_setup_after_integrity():
    from playconsole.create_app import _CREATE_JS
    i = _CREATE_JS.index("appIntegrityProtectionConfig',")
    j = _CREATE_JS.index("'/setup', null, '', 'GET'")
    assert i < j and "readyTries" in _CREATE_JS


def test_result_app_id_create_failure_raises_plain_error():
    # createAppV2 itself failed → no app exists → a plain error, NOT SetupIncomplete.
    from playconsole.create_app import _result_app_id, PlayConsoleError, SetupIncomplete
    for out in ({"ok": False, "steps": [
                    {"name": "createAppV2", "status": 403, "ok": False, "body": "denied"}]},
                {"ok": False, "appId": None, "steps": [
                    {"name": "createAppV2", "status": 200, "ok": True, "body": "{}"}]}):
        try:
            _result_app_id(out)
        except SetupIncomplete:
            raise AssertionError("create failure must not be SetupIncomplete")
        except PlayConsoleError:
            pass
        else:
            raise AssertionError("expected a create failure")


def test_result_app_id_setup_failure_is_incomplete_and_keeps_id():
    # createAppV2 ok but a follow-up failed → SetupIncomplete carrying the app id,
    # so the caller can still surface the (real, created) app.
    from playconsole.create_app import _result_app_id, SetupIncomplete
    ok_create = {"name": "createAppV2", "status": 200, "ok": True, "body": "{}"}
    ok_sign = {"name": "appSigning", "status": 200, "ok": True, "body": "{}"}
    cases = {
        "497": {"ok": False, "appId": "497", "steps": [
            ok_create, {"name": "appSigning", "status": 429, "ok": False, "body": "x"}]},
        "498": {"ok": False, "appId": "498", "steps": [
            ok_create, ok_sign,
            {"name": "appIntegrity", "status": 429, "ok": False, "body": "x"}]},
    }
    for app_id, out in cases.items():
        try:
            _result_app_id(out)
        except SetupIncomplete as e:
            assert e.app_id == app_id
            assert app_id in str(e)
        else:
            raise AssertionError(f"expected SetupIncomplete for {app_id}")


def test_direct_refuses_game_and_paid():
    import asyncio
    from playconsole.create_app import create_app_direct, PlayConsoleError
    cfg = Config(developer_id="1", cdp_port=9222)
    for kw in ({"is_game": True}, {"is_free": False}):
        try:
            asyncio.run(create_app_direct(cfg, app_name="x", **kw))
        except PlayConsoleError as e:
            assert "not in the captured" in str(e)
        else:
            raise AssertionError(f"{kw} should have been refused")


def test_env_overrides_file(tmp_path=None):
    # a real env var wins over .env; here .env is absent so env is the only source
    os.environ["PLAY_DEVELOPER_ID"] = "123456789012345678"
    os.environ["PLAY_CDP_HOST"] = "10.0.0.5"
    try:
        cfg = load_config(env_path="/nonexistent/.env")
        assert cfg.developer_id == "123456789012345678"
        assert cfg.cdp_host == "10.0.0.5"
    finally:
        del os.environ["PLAY_DEVELOPER_ID"]
        del os.environ["PLAY_CDP_HOST"]


def test_cooldown_pure_logic():
    # Pure decision function: no files, no clock — pass events + now directly.
    from playconsole.quota_guard import cooldown_remaining
    kw = dict(min_interval=60.0, base=900.0, cap=3600.0)

    # empty / all-clear
    assert cooldown_remaining([], 1000.0, **kw) == (0.0, "")

    # one 429 at t=1000: wait `base` (900). At t=1300, 600s remain.
    rem, why = cooldown_remaining([{"ts": 1000.0, "kind": "429"}], 1300.0, **kw)
    assert abs(rem - 600.0) < 1e-6 and "429" in why

    # backoff doubles per CONSECUTIVE 429: two in a row → 2*base = 1800.
    rem, _ = cooldown_remaining(
        [{"ts": 900.0, "kind": "429"}, {"ts": 1000.0, "kind": "429"}], 1000.0, **kw)
    assert abs(rem - 1800.0) < 1e-6

    # backoff is capped: many 429s never exceed `cap`.
    ev = [{"ts": 1000.0, "kind": "429"} for _ in range(10)]
    rem, _ = cooldown_remaining(ev, 1000.0, **kw)
    assert abs(rem - 3600.0) < 1e-6

    # a success RESETS the trailing-429 run → only the min-interval applies.
    ev = [{"ts": 1000.0, "kind": "429"}, {"ts": 1001.0, "kind": "ok"}]
    rem, why = cooldown_remaining(ev, 1030.0, **kw)   # 29s since the ok
    assert abs(rem - 31.0) < 1e-6 and "spacing" in why

    # long-ago events don't block.
    assert cooldown_remaining(
        [{"ts": 0.0, "kind": "429"}], 100000.0, **kw) == (0.0, "")


def test_cooldown_blocks_create_before_touching_chrome():
    # A recorded 429 must make create_app_direct raise QuotaCooldown WITHOUT any CDP
    # connect (cdp_port points nowhere; if the guard didn't fire we'd get a connect
    # error instead). --force must bypass it.
    import asyncio
    import tempfile
    from playconsole import quota_guard
    from playconsole.create_app import create_app_direct, QuotaCooldown
    with tempfile.TemporaryDirectory() as d:
        hist = os.path.join(d, "hist.json")
        cfg = Config(developer_id="1", cdp_port=9, create_history_file=hist,
                     quota_cooldown=900.0)
        quota_guard.record(cfg, "429")
        try:
            asyncio.run(create_app_direct(cfg, app_name="x", package="com.example.app"))
        except QuotaCooldown as e:
            assert e.wait_seconds > 0 and "cooldown" in str(e)
        else:
            raise AssertionError("a recent 429 must trigger QuotaCooldown")
        # force=True skips the guard, so it proceeds to the Chrome connect — stubbed
        # here so the test can never reach a live relay/browser and send a request.
        create_app = importlib.import_module("playconsole.create_app")

        class _Reached(Exception):
            pass

        async def _no_connect(_cfg):
            raise _Reached()
        orig = create_app.Cdp.connect
        create_app.Cdp.connect = _no_connect
        try:
            asyncio.run(create_app_direct(cfg, app_name="x", package="com.example.app",
                                          force=True))
        except QuotaCooldown:
            raise AssertionError("force=True must bypass the cooldown guard")
        except _Reached:
            pass
        else:
            raise AssertionError("expected the (stubbed) Chrome connect to be reached")
        finally:
            create_app.Cdp.connect = orig


def test_record_outcome_logs_create_step_only():
    import tempfile
    from playconsole import quota_guard
    from playconsole.create_app import _record_outcome
    with tempfile.TemporaryDirectory() as d:
        hist = os.path.join(d, "hist.json")
        cfg = Config(developer_id="1", create_history_file=hist)
        # a 429 create is recorded as "429"
        _record_outcome(cfg, {"steps": [
            {"name": "createAppV2", "status": 429, "ok": False, "body": "x"}]})
        # a successful create is recorded as "ok" (signing 429 does NOT overwrite it)
        _record_outcome(cfg, {"steps": [
            {"name": "createAppV2", "status": 200, "ok": True, "body": "{}"},
            {"name": "appSigning", "status": 429, "ok": False, "body": "x"}]})
        events = quota_guard._load(quota_guard._path(cfg))
        assert [e["kind"] for e in events] == ["429", "ok"]


def test_config_cooldown_env_overrides():
    os.environ["PLAY_DEVELOPER_ID"] = "123456789012345678"
    os.environ["PLAY_QUOTA_COOLDOWN"] = "120"
    os.environ["PLAY_CREATE_MIN_INTERVAL"] = "30"
    try:
        cfg = load_config(env_path="/nonexistent/.env")
        assert cfg.quota_cooldown == 120.0
        assert cfg.create_min_interval == 30.0
    finally:
        for k in ("PLAY_DEVELOPER_ID", "PLAY_QUOTA_COOLDOWN", "PLAY_CREATE_MIN_INTERVAL"):
            del os.environ[k]


def test_app_name_and_package_length_limits():
    from playconsole.create_app import (validate_app_name, validate_package,
                                           PlayConsoleError)
    assert validate_app_name("  " + "a" * 30 + " ") == "a" * 30
    pkg150 = "a." + "b" * 148
    assert validate_package(pkg150) == pkg150
    for fn, bad in ((validate_app_name, "a" * 31), (validate_app_name, "   "),
                    (validate_package, pkg150 + "c")):
        try:
            fn(bad)
        except PlayConsoleError:
            pass
        else:
            raise AssertionError(f"{fn.__name__}({bad[:20]!r}…) should be refused")


def _ok(name):
    return {"name": name, "status": 200, "ok": True, "body": "{}"}


def test_result_signed_out_is_session_expired():
    from playconsole.create_app import _result_app_id, SessionExpired
    try:
        _result_app_id({"ok": False, "signedOut": True, "steps": [],
                        "error": "no SAPISID cookie in this tab"})
    except SessionExpired as e:
        assert "login required" in str(e)
    else:
        raise AssertionError("a tab without SAPISID means not signed in")


def test_result_package_check_gates_the_create():
    # Values captured 2026-09-17: 1 free, 4 in use (existing app), 2 deleted app's
    # package; invalid name → HTTP 400. The form creates only on 1 or 2.
    from playconsole.create_app import _result_app_id, PackageUnavailable
    def check(status, availability, body="{}"):
        return {"name": "packageCheck", "status": status, "ok": status == 200,
                "body": body, "availability": availability}
    for chk, words in ((check(200, 4, '{"1":4}'), "already in use"),
                       (check(200, 3, '{"1":3}'), "not on Android"),
                       (check(200, None, "{}"), "check failed"),
                       (check(400, None, '{"1":3}'), "HTTP 400")):
        try:
            _result_app_id({"ok": False, "steps": [chk]})
        except PackageUnavailable as e:
            assert words in str(e) and "nothing was created" in str(e), str(e)
        else:
            raise AssertionError(f"{chk} must stop before createAppV2")
    for availability in (1, 2):
        steps = [check(200, availability), _ok("createAppV2"), _ok("appSigning"),
                 _ok("appIntegrity"), _ok("ready")]
        assert _result_app_id({"ok": True, "appId": "497", "steps": steps}) == "497"


def test_create_js_call_order():
    from playconsole.create_app import _CREATE_JS
    order = [":checkPackageNameAvailability'", "':createAppV2'",
             "/appSigning:autoEnrollNewApp'", "/appIntegrityProtectionConfig'",
             "'/setup', null, '', 'GET'"]
    positions = [_CREATE_JS.index(k) for k in order]
    assert positions == sorted(positions), positions
    # create only on availability 1 or 2, exactly like the console form
    assert "availability === 1 || availability === 2" in _CREATE_JS


class _FakeCdp:
    """Scripted stand-in for playconsole.cdp.Cdp (no browser)."""
    closed = False

    def __init__(self, evaluate_results):
        self.results = list(evaluate_results)
        self.calls = []

    async def send(self, method, params=None, session=None, timeout=15.0):
        from playconsole.cdp import CdpError
        self.calls.append(method)
        if method == "Target.createTarget":
            return {"targetId": "T1"}
        if method == "Target.attachToTarget":
            return {"sessionId": "S1"}
        if method == "Runtime.evaluate":
            r = self.results.pop(0)
            if isinstance(r, Exception):
                raise r
            return {"result": {"value": r}}
        return {}


def test_open_tab_waits_through_context_churn():
    import asyncio
    from playconsole.cdp import CdpError
    from playconsole.create_app import _open_console_tab
    url = "https://play.google.com/console/u/0/developers/1/app-list"
    cdp = _FakeCdp([CdpError("Runtime.evaluate: Cannot find default execution context"),
                    "about:blank|complete|false",
                    f"{url}|loading|true",
                    f"{url}|complete|true"])
    tab = asyncio.run(_open_console_tab(cdp, Config(developer_id="1")))
    assert tab["target_id"] == "T1" and "Target.closeTarget" not in cdp.calls


def test_open_tab_closes_its_tab_on_failure():
    import asyncio
    from playconsole.create_app import _open_console_tab, SessionExpired
    cdp = _FakeCdp(["https://accounts.google.com/signin|complete|true"])
    try:
        asyncio.run(_open_console_tab(cdp, Config(developer_id="1")))
    except SessionExpired:
        pass
    else:
        raise AssertionError("login page must raise SessionExpired")
    assert cdp.calls[-1] == "Target.closeTarget", cdp.calls


def test_form_flow_validates_before_touching_chrome():
    import asyncio
    from playconsole.create_app import PlayConsoleError
    called = []
    create_app = importlib.import_module("playconsole.create_app")
    orig = create_app.ensure_relay
    create_app.ensure_relay = lambda cfg: called.append(cfg)
    try:
        for kw in ({"app_name": "x"}, {"app_name": "x", "package": "bad"},
                   {"app_name": "a" * 31, "package": "com.ok.app"}):
            try:
                asyncio.run(create_app.create_app_form(Config(developer_id="1"), **kw))
            except PlayConsoleError:
                pass
            else:
                raise AssertionError(f"{kw} should be refused")
    finally:
        create_app.ensure_relay = orig
    assert not called, "the relay/Chrome must not be touched for invalid input"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all checks passed")
