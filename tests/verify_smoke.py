"""End-to-end smoke test of the REAL --form browser helpers (playconsole/create_app.py).

Runs the actual --form helpers (_type_into / _click_radio / _check_all_declarations
/ _trusted_click / _wait_for_app_id / _screenshot) against a local page with the
same field map as the live create form (aria-labelled name + package inputs,
labelled App/Game + Free/Paid radios, two checkboxes, a "Create app" button that
navigates to /app/<id>/…). No Google, no login, no real app.

    python tests/verify_smoke.py     # prints VERIFIED ... or raises
"""
from __future__ import annotations

import asyncio
import http.server
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import nodriver as uc  # noqa: E402

from playconsole.config import Config  # noqa: E402
from playconsole.create_app import (  # noqa: E402
    _APP_NAME_SELECTOR, _PACKAGE_SELECTOR, _check_all_declarations, _click_radio,
    _create_button, _screenshot, _trusted_click, _type_into, _verify_form,
    _wait_for_app_id,
)
from playconsole.create_app import PlayConsoleError  # noqa: E402


def find_chrome() -> str:
    """Chrome binary for the TEST's own throwaway headless browser only. The tool
    itself never launches Chrome; this lives here so the package contains no
    launcher. $CHROME_BINARY overrides auto-detect."""
    import shutil
    override = os.environ.get("CHROME_BINARY")
    if override and Path(override).exists():
        return override
    if sys.platform == "darwin":
        cands = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    elif sys.platform.startswith("win"):
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        cands = [rf"{pf}\Google\Chrome\Application\chrome.exe"]
    else:
        cands = [p for n in ("google-chrome", "chromium") if (p := shutil.which(n))]
    for c in cands:
        if Path(c).exists():
            return c
    raise FileNotFoundError("Chrome not found; set CHROME_BINARY")

FORM = b"""<!doctype html><html><body>
<input type="text" placeholder="search">
<input type="text" aria-label="App name">
<input type="text" aria-label="App package name">
<div><label><input type="radio" name="t">App</label></div>
<div><label><input type="radio" name="t">Game</label></div>
<div><label><input type="radio" name="p">Free</label></div>
<div><label><input type="radio" name="p">Paid</label></div>
<input type="checkbox"><input type="checkbox">
<h1><span>Create app</span></h1>
<button onclick="location.href='/app/998877/app-dashboard'">Create app</button>
</body></html>"""

HTTP_PORT = 8899
CDP_PORT = 9334


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_port(port: int, timeout: float = 20.0) -> None:
    end = time.monotonic() + timeout
    while not _port_open("127.0.0.1", port):
        if time.monotonic() > end:
            raise RuntimeError(f"port {port} never opened")
        time.sleep(0.3)


async def run() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pc-verify-"))
    (tmp / "form.html").write_bytes(FORM)
    profile = tmp / "profile"

    # local HTTP server for the mock form (so the Create navigation is same-origin)
    handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=str(tmp), **k)
    httpd = http.server.HTTPServer(("127.0.0.1", HTTP_PORT), handler)
    httpd.RequestHandlerClass.log_message = lambda *a, **k: None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    # throwaway debug Chrome — NOT the user's profile, NOT logged in
    chrome = subprocess.Popen(
        [find_chrome(), "--headless=new", f"--remote-debugging-port={CDP_PORT}",
         f"--user-data-dir={profile}", "--no-first-run", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        _wait_port(CDP_PORT)
        cfg = Config(developer_id="1", cdp_port=CDP_PORT, screenshot_dir=str(tmp),
                     element_timeout=10, create_timeout=15)
        browser = await uc.start(host=cfg.cdp_host, port=cfg.cdp_port)
        tab = await browser.get(f"http://127.0.0.1:{HTTP_PORT}/form.html", new_tab=True)

        # 1) name + package typed into the right fields (not the search box)
        await _type_into(tab, cfg, _APP_NAME_SELECTOR, "VerifyApp")
        await _type_into(tab, cfg, _PACKAGE_SELECTOR, "com.verify.app")
        search = await tab.evaluate(
            "document.querySelector('[placeholder=search]').value || 'EMPTY'",
            return_by_value=True)
        assert search == "EMPTY", f"typed into the search box: {search!r}"

        # 2) radios chosen by their exact label, and actually selected
        await _click_radio(tab, cfg, "App")
        await _click_radio(tab, cfg, "Free")
        picked = await tab.evaluate(
            "[...document.querySelectorAll('input[type=radio]')]"
            ".filter(r => r.checked).map(r => r.parentElement.innerText.trim()).join(',')",
            return_by_value=True)
        assert picked == "App,Free", f"wrong radios selected: {picked!r}"

        # 3) declarations (verifies _check_all_declarations actually toggles them)
        await _check_all_declarations(tab, cfg)
        all_checked = await tab.evaluate(
            "Array.from(document.querySelectorAll('input[type=checkbox]'))"
            ".every(c=>c.checked)?'1':'0'", return_by_value=True)
        assert all_checked == "1", "checkboxes not all checked"

        # 4) the pre-submit gate: correct state passes, a wrong radio is refused
        await _verify_form(tab, app_name="VerifyApp", package="com.verify.app",
                           is_game=False, is_free=True)
        await _click_radio(tab, cfg, "Game")
        try:
            await _verify_form(tab, app_name="VerifyApp", package="com.verify.app",
                               is_game=False, is_free=True)
        except PlayConsoleError as e:
            assert "NOT submitted" in str(e)
        else:
            raise AssertionError("the gate accepted Game when App was requested")
        await _click_radio(tab, cfg, "App")

        # 5) submit via the real <button>, not the "Create app" heading
        button = await _create_button(tab, cfg)
        assert (await button.apply("(el) => el.tagName")) == "BUTTON"
        await _trusted_click(button)
        app_id = await _wait_for_app_id(tab, cfg)
        assert app_id == "998877", f"wrong app id: {app_id!r}"

        # 6) screenshot path (verifies _screenshot writes a file)
        shot = await _screenshot(tab, cfg)
        assert Path(shot).is_file(), f"screenshot not written: {shot}"

        print(f"VERIFIED: name + package typed, App/Free selected, 2 declarations checked, "
              f"wrong-radio gate refused, real button (not heading) submitted → "
              f"app_id={app_id}, screenshot={Path(shot).name}")
        await tab.close()
    finally:
        chrome.terminate()
        httpd.shutdown()


if __name__ == "__main__":
    uc.loop().run_until_complete(run())
