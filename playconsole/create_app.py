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

We drive Chrome with nodriver (real Chrome over CDP, no webdriver fingerprints)
attached to a dedicated, already-signed-in profile. Headless by default: no
visible window, but the browser engine still runs, which is what mints the token.

Everything AFTER create (bundle upload, listing, rollout) stays on the
service-account androidpublisher REST API — see README, "Handoff".
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket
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
# fails, re-run with PLAY_HEADLESS=0, inspect the create form, update this.
# ponytail: selectors track the live Play Console DOM — the known upgrade point.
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

    Requires a browser that is ALREADY signed in to the Play Console (attach to a
    debug-port Chrome you logged into, or a launch-mode profile you logged into
    once). This does NOT automate login — if no session is present it raises
    SessionExpired("session login required"). Does NOT set the package name (on
    Play it binds on first bundle upload). Raises PlayConsoleError (with a
    screenshot) on any other browser-step failure.
    """
    import nodriver as uc  # lazy: pure helpers + REST-only users need no browser dep

    if not app_name or not app_name.strip():
        raise PlayConsoleError("app_name is required")
    language = language or cfg.default_language
    url = _CREATE_URL.format(dev_id=cfg.developer_id)

    if cfg.attach_mode:
        # Attach to a debug-port Chrome: the configured port, else one discovered
        # via DevToolsActivePort, else (only if autolaunch) a spawned dedicated
        # one. We open a NEW tab and, on exit, close only that tab — never the
        # browser we attached to.
        port, ws_url = await _resolve_cdp(cfg)
        if ws_url:
            browser = await _attach_ws(uc, cfg.cdp_host, port, ws_url,
                                       cfg.approve_timeout)
        else:
            browser = await uc.start(host=cfg.cdp_host, port=port)
    else:
        profile = Path(cfg.chrome_profile_dir).expanduser()
        profile.mkdir(parents=True, exist_ok=True)
        browser = await uc.start(
            user_data_dir=str(profile), headless=cfg.headless,
            browser_args=[f"--lang={language}"])

    tab = None
    try:
        tab = await browser.get(url, new_tab=cfg.attach_mode)
        await _guard_signed_in(tab, cfg)
        return await _fill_and_submit(
            tab, cfg, app_name=app_name.strip(), is_game=is_game, is_free=is_free)
    finally:
        if cfg.attach_mode:
            if tab is not None:
                try:
                    await tab.close()
                except Exception:
                    pass  # leaving a tab open is never worth crashing the caller
        else:
            browser.stop()


def _port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _cdp_reachable(host: str, port: int, timeout: float = 0.5) -> bool:
    # True only if the port serves GET /json/version, which uc.start() needs.
    # Chrome's chrome://inspect remote-debugging toggle accepts TCP but 404s every
    # /json/* endpoint — that Chrome is attached via _attach_ws instead.
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/json/version",
                                    timeout=timeout) as r:
            return r.status == 200
    except (OSError, ValueError):
        return False


def _default_chrome_user_data_dir() -> Path | None:
    """The OS-default Chrome user-data-dir, where DevToolsActivePort is written
    when your everyday Chrome has remote debugging on."""
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Google" / "Chrome"
    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA")
        return Path(local) / "Google" / "Chrome" / "User Data" if local else None
    return home / ".config" / "google-chrome"


def _discover_cdp_endpoints(cfg: Config) -> list[tuple[int, str]]:
    """(port, browser ws path) pairs from DevToolsActivePort files — Chrome writes
    the port on line 1 and /devtools/browser/<id> on line 2 whenever remote
    debugging is on (--remote-debugging-port or the chrome://inspect toggle). We
    check our dedicated profile and the OS-default Chrome profile."""
    found: list[tuple[int, str]] = []
    for d in (Path(cfg.chrome_profile_dir).expanduser(), _default_chrome_user_data_dir()):
        if not d:
            continue
        try:
            lines = (d / "DevToolsActivePort").read_text().splitlines()
            port, path = int(lines[0].strip()), lines[1].strip()
        except (OSError, ValueError, IndexError):
            continue
        if port not in (p for p, _ in found):
            found.append((port, path))
    return found


async def _attach_ws(uc, host: str, port: int, ws_url: str, approve_timeout: float):
    """Attach nodriver straight to a browser WebSocket, skipping the GET
    /json/version lookup uc.start() does — the chrome://inspect toggle serves only
    the WebSocket. This mirrors uc.start()'s connect-existing path after that
    lookup; nodriver 0.50 routes every tab over this one socket (flatten sessions).

    The toggle holds every handshake until you click Allow on Chrome's "Allow
    remote debugging?" prompt, so we open the socket ourselves with
    approve_timeout — nodriver's own aopen() uses websockets' 10s default, too
    short for a human click. attach() then sees an open socket and reuses it."""
    import websockets
    from nodriver.core.connection import MAX_SIZE, PING_TIMEOUT

    browser = uc.Browser(uc.Config(host=host, port=port))
    browser.websocket_url = ws_url
    print(f"Attaching to your Chrome on port {port} — click Allow on Chrome's "
          f"'Allow remote debugging?' prompt (waiting up to {approve_timeout:.0f}s).",
          file=sys.stderr, flush=True)
    try:
        browser.socket = await websockets.connect(
            ws_url, open_timeout=approve_timeout, ping_timeout=PING_TIMEOUT,
            max_size=MAX_SIZE)
    except TimeoutError as e:
        raise PlayConsoleError(
            f"Chrome did not accept the debugging connection within "
            f"{approve_timeout:.0f}s — click Allow on its 'Allow remote debugging?' "
            f"prompt (raise PLAY_APPROVE_TIMEOUT for more time).") from e
    browser._listener_task = asyncio.create_task(browser._listener())
    uc.util.get_registered_instances().add(browser)
    await browser.attach()
    await browser.update_targets()
    return browser


async def _resolve_cdp(cfg: Config) -> tuple[int, str | None]:
    """Return (port, ws_url) to attach to. ws_url is None when the port serves
    /json/version (uc.start can attach normally); it is the browser WebSocket from
    DevToolsActivePort when it does not (the chrome://inspect toggle). Order: the
    configured port, then discovered Chromes, then — only when PLAY_CDP_AUTOLAUNCH
    is set — a freshly spawned dedicated Chrome."""
    if cfg.cdp_port and _cdp_reachable(cfg.cdp_host, cfg.cdp_port):
        return cfg.cdp_port, None
    for port, path in _discover_cdp_endpoints(cfg):
        if _cdp_reachable(cfg.cdp_host, port):
            return port, None
        if _port_open(cfg.cdp_host, port):
            return port, f"ws://{cfg.cdp_host}:{port}{path}"
    if not cfg.cdp_autolaunch:
        raise PlayConsoleError(
            f"no Chrome is exposing CDP (checked port {cfg.cdp_port} and any "
            f"DevToolsActivePort files). This script never opens your everyday "
            f"Chrome for you. Do ONE of:\n"
            f"  1. enable chrome://inspect/#remote-debugging on your Chrome;\n"
            f"  2. python -m playconsole.launch_chrome  (own terminal), sign in, "
            f"leave it open;\n"
            f"  3. set PLAY_CDP_AUTOLAUNCH=1 to spawn a dedicated Chrome window.")
    from .launch_chrome import launch
    port = cfg.cdp_port or 9222
    launch(port, cfg.chrome_profile_dir)              # detached; returns at once
    deadline = time.monotonic() + cfg.launch_timeout
    while not _cdp_reachable(cfg.cdp_host, port):
        if time.monotonic() > deadline:
            raise PlayConsoleError(
                f"launched a debug Chrome but CDP port {port} did not open within "
                f"{cfg.launch_timeout:.0f}s")
        await asyncio.sleep(0.5)
    return port, None


async def _guard_signed_in(tab, cfg: Config) -> None:
    url = await tab.evaluate("location.href", return_by_value=True) or ""
    if _LOGIN_HOST in url:
        where = (f"the Chrome on {cfg.cdp_host}:{cfg.cdp_port}" if cfg.attach_mode
                 else f"the profile at {cfg.chrome_profile_dir!r}")
        raise SessionExpired(
            f"session login required — {where} is not signed in to the Play "
            f"Console. Sign in at {_CONSOLE_URL} in that browser, then re-run.")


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
