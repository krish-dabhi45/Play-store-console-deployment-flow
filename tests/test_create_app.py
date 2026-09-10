"""Runnable checks for the pure logic — no browser, no network.

    python -m pytest    # or:    python tests/test_create_app.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playconsole.config import Config, _as_bool, load_config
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
    assert ok.headless is True
    for bad in ("", "not-a-number", "12ab34"):
        try:
            Config(developer_id=bad)
        except Exception:
            continue
        raise AssertionError(f"{bad!r} should have been rejected")


def test_attach_mode():
    assert Config(developer_id="1").attach_mode is False
    cfg = Config(developer_id="1", cdp_port=9222)
    assert cfg.attach_mode is True
    assert cfg.cdp_host == "127.0.0.1"
    assert cfg.cdp_autolaunch is False   # off by default: never surprise-spawn a window
    # pydantic coerces the string form the env/.env delivers
    assert Config(developer_id="1", cdp_port="9222").cdp_port == 9222


def test_cdp_reachable_closed():
    from playconsole.create_app import _cdp_reachable
    # A port nothing is on → False, fast, no exception.
    assert _cdp_reachable("127.0.0.1", 1, timeout=0.2) is False


def test_cdp_reachable_rejects_port_without_json_endpoints():
    import http.server
    import threading
    from playconsole.create_app import _cdp_reachable

    class NotFound(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), NotFound)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert _cdp_reachable("127.0.0.1", srv.server_address[1]) is False
    finally:
        srv.shutdown()


def test_discover_cdp_endpoints():
    import os
    import tempfile
    from playconsole.create_app import _discover_cdp_endpoints
    d = tempfile.mkdtemp()
    # Chrome's DevToolsActivePort: first line is the port, second the ws path.
    with open(os.path.join(d, "DevToolsActivePort"), "w") as f:
        f.write("54321\n/devtools/browser/abc123\n")
    cfg = Config(developer_id="1", cdp_port=9222, chrome_profile_dir=d)
    assert (54321, "/devtools/browser/abc123") in _discover_cdp_endpoints(cfg)
    # A dir with no file yields nothing from that dir.
    empty = tempfile.mkdtemp()
    cfg2 = Config(developer_id="1", cdp_port=9222, chrome_profile_dir=empty)
    # (may still find the OS-default Chrome's port on this machine; only assert our file isn't falsely reported)
    assert 54321 not in [p for p, _ in _discover_cdp_endpoints(cfg2)]


def test_env_overrides_file(tmp_path=None):
    # a real env var wins over .env; here .env is absent so env is the only source
    os.environ["PLAY_DEVELOPER_ID"] = "123456789012345678"
    os.environ["PLAY_HEADLESS"] = "0"
    try:
        cfg = load_config(env_path="/nonexistent/.env")
        assert cfg.developer_id == "123456789012345678"
        assert cfg.headless is False
    finally:
        del os.environ["PLAY_DEVELOPER_ID"]
        del os.environ["PLAY_HEADLESS"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all checks passed")
