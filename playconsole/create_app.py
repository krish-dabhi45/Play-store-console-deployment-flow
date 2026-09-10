"""Create a new app SHELL in the Google Play Console — the one step the public
androidpublisher API cannot do.

Why a browser at all (verified against a live create-app network capture, not
guessed): Play Console gates app creation behind `leafblower`, Google's browser
attestation (BotGuard family). The create request only succeeds when accompanied
by an attestation token that is the OUTPUT of running Google's obfuscated JS in a
real browser engine against a single-use, seconds-lived server nonce. It is not a
hash and cannot be minted by an HTTP client no matter how correct the cookies +
SAPISIDHASH are — authentication answers "who are you", the token answers "was
this a real browser". So THIS step must run inside a real Chrome engine.

ATTACH-ONLY: this never launches a browser. It attaches over CDP (nodriver, no
webdriver fingerprint) to a Chrome YOU already started with --remote-debugging-
port and signed in, and drives the create there. If no debug port is found it
stops with a message. The browser engine (yours) is what mints the token.

Everything AFTER create (bundle upload, listing, rollout) stays on the
service-account androidpublisher REST API — see README, "Handoff".
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from .config import Config

_APP_ID_IN_URL = re.compile(r"/app/(\d+)/")
_CREATE_URL = ("https://play.google.com/console/u/0/developers/{dev_id}"
               "/create-new-app")
_LOGIN_HOST = "accounts.google.com"

# The ONE maintenance point. Play Console is an Angular/Material app with no
# stable element ids, so the flow is driven by visible label/button TEXT (stable
# across releases) wherever possible, and by these selectors otherwise. If a step
# fails, attach to a VISIBLE Chrome (so you can watch), inspect the create form,
# and update this. ponytail: selectors track the live Play Console DOM — the
# known upgrade point.
#
# App-name field: tried most-specific first. The bare input[type=text] is LAST
# because the console shell has a top-bar search box that also matches it — the
# specific selectors above avoid grabbing that instead of the form field.
_APP_NAME_SELECTORS = (
    "input[aria-label*='app name' i]",
    "input[formcontrolname*='name' i]",
    "input[type=text]",
)


class PlayConsoleError(RuntimeError):
    pass


class SessionExpired(PlayConsoleError):
    """The profile is not signed in to Google — a human login is required."""


_CONSOLE_URL = "https://play.google.com/console"


async def create_app(cfg: Config, *, app_name: str, language: str | None = None,
                     is_game: bool = False, is_free: bool = True) -> str:
    """Create the app record and return its numeric Play Console app id.

    ATTACH-ONLY: this never launches a browser. It attaches to a Chrome already
    exposing a CDP debug port and drives the create there. If no debug port is
    found it raises PlayConsoleError telling you to start one. Requires that Chrome
    to be signed in to the Play Console (else SessionExpired). Does NOT set the
    package name (on Play it binds on first bundle upload). Raises PlayConsoleError
    (with a screenshot) on any other browser-step failure.
    """
    import nodriver as uc  # lazy: pure helpers + REST-only users need no browser dep

    if not app_name or not app_name.strip():
        raise PlayConsoleError("app_name is required")
    url = _CREATE_URL.format(dev_id=cfg.developer_id)

    # Attach to the existing debug Chrome. Open a NEW tab and, on exit, close only
    # that tab — never touch the browser itself (it is the user's own).
    browser = await _open_browser(cfg, uc)
    tab = None
    try:
        tab = await browser.get(url, new_tab=True)
        await _guard_signed_in(tab, cfg)
        return await _fill_and_submit(
            tab, cfg, app_name=app_name.strip(), is_game=is_game, is_free=is_free)
    finally:
        if tab is not None:
            try:
                await tab.close()
            except Exception:
                pass  # leaving a tab open is never worth crashing the caller


def _cdp_ws_url(host: str, port: int, timeout: float = 1.5) -> str | None:
    """The browser-level webSocketDebuggerUrl if host:port is a REAL, attachable
    CDP endpoint, else None. A plain TCP-open check is not enough: a stale
    DevToolsActivePort, a non-Chrome process, or a chrome://inspect-toggle
    endpoint (whose CDP is gated behind Chrome's manual 'Allow' approval and does
    not serve an attachable /json/version) all accept a socket but cannot be
    driven. Only an endpoint that returns this URL is usable by nodriver."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/json/version",
                                    timeout=timeout) as r:
            return json.loads(r.read().decode()).get("webSocketDebuggerUrl")
    except Exception:
        return None


def _default_chrome_user_data_dir() -> Path | None:
    """The OS-default Chrome user-data-dir, where DevToolsActivePort is written
    when you enable chrome://inspect/#remote-debugging on your everyday Chrome."""
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Google" / "Chrome"
    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA")
        return Path(local) / "Google" / "Chrome" / "User Data" if local else None
    return home / ".config" / "google-chrome"


def _discover_cdp_ports(cfg: Config) -> list[int]:
    """CDP ports found in DevToolsActivePort files — the file Chrome writes (first
    line = port) whenever it runs with remote debugging on. We check our dedicated
    profile and the OS-default Chrome profile. This finds a Chrome that YOU already
    started with --remote-debugging-port; a normal Chrome with debugging OFF writes
    no such file, so there is nothing to discover — that is a real limit, not a
    bug. This tool never starts a Chrome itself."""
    ports: list[int] = []
    for d in (Path(cfg.chrome_profile_dir).expanduser(), _default_chrome_user_data_dir()):
        if not d:
            continue
        try:
            first = (d / "DevToolsActivePort").read_text().splitlines()[0].strip()
            port = int(first)
        except (OSError, ValueError, IndexError):
            continue
        if port not in ports:
            ports.append(port)
    return ports


def _attachable_ports(cfg: Config) -> list[int]:
    """Ports that are REAL, attachable CDP endpoints (validated via /json/version):
    the configured one first, then any discovered from DevToolsActivePort."""
    out: list[int] = []
    for port in ([cfg.cdp_port] if cfg.cdp_port else []) + _discover_cdp_ports(cfg):
        if port and port not in out and _cdp_ws_url(cfg.cdp_host, port):
            out.append(port)
    return out


def _no_port_message(cfg: Config, attach_error: Exception | None = None) -> str:
    port = cfg.cdp_port or 9222
    detail = ""
    if attach_error is not None:
        detail = (f"\nA CDP port was reachable but could not be driven "
                  f"({attach_error}). If you enabled chrome://inspect/#remote-"
                  f"debugging, that endpoint is NOT usable — it needs Chrome's "
                  f"manual 'Allow debugging' approval. Use the --remote-debugging-"
                  f"port flag below instead.")
    return (
        f"No Chrome debugging port found. This tool never opens a browser — it "
        f"only attaches to a Chrome you already started with a debug port.{detail}\n"
        f"Start Chrome ONCE with a debug port, sign in to the Play Console, and "
        f"leave it open:\n"
        f"  macOS:   \"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome\" "
        f"--remote-debugging-port={port} --user-data-dir=\"$HOME/pc-chrome\"\n"
        f"  Windows: \"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe\" "
        f"--remote-debugging-port={port} --user-data-dir=\"%USERPROFILE%\\pc-chrome\"\n"
        f"Then re-run. (PLAY_CDP_PORT={port} must match the port you used.)")


async def _open_browser(cfg: Config, uc):
    """Attach to a Chrome already exposing a CDP debug port. Never launches one.

    Finds a validated endpoint (configured port + any discovered from
    DevToolsActivePort) and attaches. If none is attachable, raises with clear
    instructions — it does NOT spawn a window."""
    last_err: Exception | None = None
    for port in _attachable_ports(cfg):
        try:
            return await uc.start(host=cfg.cdp_host, port=port)
        except Exception as e:                      # gated/incompatible endpoint
            last_err = e
    raise PlayConsoleError(_no_port_message(cfg, last_err))


async def _guard_signed_in(tab, cfg: Config) -> None:
    # A not-signed-in Chrome bounces create-new-app to the Google login. Reading
    # the URL once can catch it mid-redirect (or too early), so poll until it
    # settles: land on the login host → not signed in; a stable non-login URL →
    # proceed (the fill step still errors loudly if it is not the create form).
    prev = None
    for _ in range(20):                              # ~6s max
        url = await tab.evaluate("location.href", return_by_value=True) or ""
        if _LOGIN_HOST in url:
            raise SessionExpired(
                f"session login required — the debug Chrome on {cfg.cdp_host} is "
                f"not signed in to the Play Console. Sign in at {_CONSOLE_URL} in "
                f"that browser, then re-run.")
        if url and url == prev:
            return
        prev = url
        await tab.sleep(0.3)


async def _fill_and_submit(tab, cfg: Config, *, app_name: str, is_game: bool,
                           is_free: bool) -> str:
    try:
        name_input = await _find_app_name_input(tab, cfg)
        await name_input.send_keys(app_name)

        # Radios + declarations are located by their visible label text.
        await _click_label(tab, cfg, "Game" if is_game else "App")
        await _click_label(tab, cfg, "Free" if is_free else "Paid")
        await _check_all_declarations(tab, cfg)

        button = await tab.find("Create app", best_match=True,
                                timeout=cfg.element_timeout)
        if button is None:
            raise PlayConsoleError("the 'Create app' button was not found")
        await _trusted_click(button)  # trusted gesture for the attestation-gated submit

        return await _wait_for_app_id(tab, cfg)
    except PlayConsoleError:
        raise
    except Exception as e:  # any nodriver/DOM error → loud, diagnosable failure
        shot = await _screenshot(tab, cfg)
        raise PlayConsoleError(
            f"create-app flow failed at the browser step: {e!r}. Screenshot: {shot}. "
            f"If an element was not found the create form DOM likely changed — "
            f"update the selectors in create_app.py.") from e


async def _find_app_name_input(tab, cfg: Config):
    """Return the app-name field, trying the specific selectors before the bare
    one (which also matches the console's top-bar search box). POLLS until one
    appears or element_timeout — the create form is an Angular app that renders
    after navigation, so a one-shot probe races the DOM and false-negatives.
    Existence is probed with a JS string result — evaluate() only unwraps truthy
    values, so a boolean check would misreport 'not found', hence '1'/'0'."""
    deadline = time.monotonic() + cfg.element_timeout
    while True:
        for sel in _APP_NAME_SELECTORS:
            present = await tab.evaluate(
                f"document.querySelector({json.dumps(sel)}) ? '1' : '0'",
                return_by_value=True)
            if present == "1":
                return await tab.select(sel, timeout=cfg.element_timeout)
        if time.monotonic() > deadline:
            raise PlayConsoleError(
                "app-name input not found (tried: " + ", ".join(_APP_NAME_SELECTORS) + ")")
        await tab.sleep(0.3)


async def _trusted_click(el) -> None:
    """Click via CDP's Input domain (real mouse events, isTrusted=true) so an
    attestation-gated form sees a genuine gesture — nodriver's default .click()
    runs el.click() through Runtime, which is isTrusted=false. Falls back to the
    plain click if the element has no layout box (e.g. off-screen), so this is a
    strict upgrade, never a regression."""
    try:
        await el.scroll_into_view()
        await el.mouse_click()
    except Exception:
        await el.click()


async def _click_label(tab, cfg: Config, text: str) -> None:
    el = await tab.find(text, best_match=True, timeout=cfg.element_timeout)
    if el is None:
        raise PlayConsoleError(f"could not find the control labelled {text!r}")
    await _trusted_click(el)


async def _check_all_declarations(tab, cfg: Config) -> None:
    """Tick every declaration checkbox on the create form. Real clicks (not JS
    value-set) so Angular registers them; only unchecked boxes are clicked."""
    boxes = await tab.select_all("input[type=checkbox]", timeout=cfg.element_timeout)
    if not boxes:
        raise PlayConsoleError("no declaration checkboxes found on the create form")
    for box in boxes:
        already = await box.apply("(el) => el.checked")
        if not already:
            await _trusted_click(box)


async def _wait_for_app_id(tab, cfg: Config) -> str:
    """A successful create navigates to …/app/<numeric id>/… — the app id is the
    path segment. Poll the URL; a timeout means attestation/validation rejected
    the create (or the form changed)."""
    deadline = time.monotonic() + cfg.create_timeout
    while time.monotonic() < deadline:
        url = await tab.evaluate("location.href", return_by_value=True) or ""
        m = _APP_ID_IN_URL.search(url)
        if m:
            return m.group(1)
        await tab.sleep(0.5)
    shot = await _screenshot(tab, cfg)
    raise PlayConsoleError(
        f"app was not created within {cfg.create_timeout:.0f}s (URL never reached "
        f"/app/<id>/). Likely an attestation or validation rejection, or a changed "
        f"form. Screenshot: {shot}")


async def _screenshot(tab, cfg: Config) -> str:
    path = Path(cfg.screenshot_dir).expanduser() / f"create_app_fail_{int(time.time())}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        await tab.save_screenshot(str(path), format="png")
    except Exception:
        return "(screenshot unavailable)"
    return str(path)


def app_id_from_url(url: str) -> str | None:
    """The numeric app id in a console URL, or None. Split out so it is unit-
    testable without a browser."""
    m = _APP_ID_IN_URL.search(url or "")
    return m.group(1) if m else None
