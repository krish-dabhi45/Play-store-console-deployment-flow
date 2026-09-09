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

import json
import re
import sys
import time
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
                     is_game: bool = False, is_free: bool = True,
                     auto_login: bool = True) -> str:
    """Create the app record and return its numeric Play Console app id.

    If the session is expired and auto_login and cfg.session_capture are set, open
    a visible window, wait for the human to sign in, then retry once — first login
    and expiry recovery share this path. Does NOT set the package name (on Play it
    binds on first bundle upload). Raises PlayConsoleError (with a screenshot) on
    any other failure.
    """
    try:
        return await _create_once(cfg, app_name=app_name, language=language,
                                  is_game=is_game, is_free=is_free)
    except SessionExpired:
        if not (auto_login and cfg.session_capture):
            raise
        await interactive_login(cfg)
        return await _create_once(cfg, app_name=app_name, language=language,
                                  is_game=is_game, is_free=is_free)


async def _create_once(cfg: Config, *, app_name: str, language: str | None,
                       is_game: bool, is_free: bool) -> str:
    """One create attempt. Raises SessionExpired if the profile is signed out."""
    import nodriver as uc  # lazy: pure helpers + REST-only users need no browser dep

    if not app_name or not app_name.strip():
        raise PlayConsoleError("app_name is required")
    language = language or cfg.default_language
    url = _CREATE_URL.format(dev_id=cfg.developer_id)

    if cfg.attach_mode:
        # Attach to a Chrome you started with --remote-debugging-port and signed
        # in once. nodriver connects instead of spawning (host+port). We open a
        # NEW tab and, on exit, close only that tab — never the user's browser.
        browser = await uc.start(host=cfg.cdp_host, port=cfg.cdp_port)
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


async def _guard_signed_in(tab, cfg: Config) -> None:
    url = await tab.evaluate("location.href", return_by_value=True) or ""
    if _LOGIN_HOST in url:
        raise SessionExpired(
            f"profile is not signed in to Google (create landed on {_LOGIN_HOST})")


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
        await button.click()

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
    one (which also matches the console's top-bar search box). Existence is probed
    with a JS string result — evaluate() only unwraps truthy values, so a boolean
    check would misreport 'not found', hence the '1'/'0' sentinel."""
    for sel in _APP_NAME_SELECTORS:
        present = await tab.evaluate(
            f"document.querySelector({json.dumps(sel)}) ? '1' : '0'",
            return_by_value=True)
        if present == "1":
            return await tab.select(sel, timeout=cfg.element_timeout)
    raise PlayConsoleError(
        "app-name input not found (tried: " + ", ".join(_APP_NAME_SELECTORS) + ")")


async def _click_label(tab, cfg: Config, text: str) -> None:
    el = await tab.find(text, best_match=True, timeout=cfg.element_timeout)
    if el is None:
        raise PlayConsoleError(f"could not find the control labelled {text!r}")
    await el.click()


async def _check_all_declarations(tab, cfg: Config) -> None:
    """Tick every declaration checkbox on the create form. Real clicks (not JS
    value-set) so Angular registers them; only unchecked boxes are clicked."""
    boxes = await tab.select_all("input[type=checkbox]", timeout=cfg.element_timeout)
    if not boxes:
        raise PlayConsoleError("no declaration checkboxes found on the create form")
    for box in boxes:
        already = await box.apply("(el) => el.checked")
        if not already:
            await box.click()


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


async def interactive_login(cfg: Config, *, timeout: float | None = None) -> None:
    """Open a VISIBLE window on the Play Console and wait until a human signs in.

    Used both for the very first login and to recapture an expired session. Cannot
    be headless — Google's 2FA needs a real window. In attach mode the human signs
    in to the already-running Chrome; in launch mode a visible browser is spawned
    against the profile (so the saved session persists for later headless runs).
    """
    import nodriver as uc

    timeout = cfg.login_timeout if timeout is None else timeout
    print("Play Console session needs a sign-in — opening a window. Sign in to "
          "play.google.com/console; this waits up to "
          f"{timeout:.0f}s and then continues automatically.", file=sys.stderr)

    if cfg.attach_mode:
        browser = await uc.start(host=cfg.cdp_host, port=cfg.cdp_port)
        tab = await browser.get(_CONSOLE_URL, new_tab=True)
        cleanup = tab.close
    else:
        profile = Path(cfg.chrome_profile_dir).expanduser()
        profile.mkdir(parents=True, exist_ok=True)
        browser = await uc.start(user_data_dir=str(profile), headless=False)
        tab = await browser.get(_CONSOLE_URL)
        cleanup = None  # stop the whole browser below
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            url = await tab.evaluate("location.href", return_by_value=True) or ""
            if _LOGIN_HOST not in url and "play.google.com/console" in url:
                await tab.sleep(1.0)  # let the session cookies settle to disk
                return
            await tab.sleep(1.0)
        raise SessionExpired(f"sign-in not completed within {timeout:.0f}s")
    finally:
        if cleanup is not None:
            try:
                await cleanup()
            except Exception:
                pass
        else:
            browser.stop()


def app_id_from_url(url: str) -> str | None:
    """The numeric app id in a console URL, or None. Split out so it is unit-
    testable without a browser."""
    m = _APP_ID_IN_URL.search(url or "")
    return m.group(1) if m else None
