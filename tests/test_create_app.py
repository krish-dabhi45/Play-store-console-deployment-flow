"""Runnable checks for the pure logic — no browser, no network.

    python -m pytest    # or:    python tests/test_create_app.py
"""
from __future__ import annotations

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

    old = os.environ.pop("PLAY_DEVELOPER_ID", None)
    try:
        with pytest.raises(ConfigError, match="PLAY_DEVELOPER_ID"):
            load_config(env_path="/nonexistent/.env")
    finally:
        if old is not None:
            os.environ["PLAY_DEVELOPER_ID"] = old


def test_cdp_config():
    cfg = Config(developer_id="1", cdp_port=9222)
    assert cfg.cdp_host == "127.0.0.1"                       # Chrome binds the debug port here
    assert Config(developer_id="1", cdp_port="9222").cdp_port == 9222  # pydantic coerces the .env string
    # relay-based connection knobs exist:
    assert cfg.cdp_autolaunch is True and cfg.relay_port == 9223
    # the direct-API / launch-mode knobs were removed with that path:
    for gone in ("headless", "default_language", "quota_cooldown", "attach_mode"):
        assert not hasattr(cfg, gone), f"{gone} should have been removed with the direct path"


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


def test_launch_chrome_importable_and_has_launch():
    # the autolaunch path (cdp.py) and the documented `python -m playconsole.launch_chrome`
    # both depend on this module + its launch(port, profile) signature.
    import inspect
    from playconsole import launch_chrome
    params = list(inspect.signature(launch_chrome.launch).parameters)
    assert params[:2] == ["port", "profile"]


def test_env_overrides_file():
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


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all checks passed")
