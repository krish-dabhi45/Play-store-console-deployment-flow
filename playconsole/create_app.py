"""Create a new Play Console app.

create_app_direct() is the only path: it calls the console's own endpoints
(calls 0-4 below) from a tab of your signed-in Chrome, attached through the local
relay (cdp_relay.py). It never starts Chrome and never drives the UI.

What the console's "Create app" form does (verified 2026-09-17, console build
play_console_ui_20260916_2240: the real form was submitted with every write
intercepted in Chrome, and the package check was captured from the form's
"Check availability" button). Base:
https://playconsoleapps-pa.clients6.google.com/v1/developers/<devId>

  0. GET  :checkPackageNameAvailability?packageName=<pkg>
         → {"1": n}  n = 1 AVAILABLE, 2 AVAILABLE_ON_PLAY_OWNED_ON_ANDROID,
                     3 AVAILABLE_ON_PLAY_UNAVAILABLE_ON_ANDROID, 4 UNAVAILABLE.
           The form continues only on 1 or 2. (Packages of existing apps → 4;
           packages of deleted apps → 2.)
  1. POST :createAppV2
         {"1":{"1":"<devId>"},"2":"<name>","3":"<lang>","4":1,"5":false,
          "6":true,"7":true,"9":{"1":true},"11":"<package>"}
         → {"1":{"1":{"1":"<devId>"},"2":{"1":"<appId>"}}}
  2. POST /apps/<appId>/appSigning:autoEnrollNewApp
         {"1":{"1":{"1":"<devId>"},"2":{"1":"<appId>"}}}
  3. POST /apps/<appId>/appIntegrityProtectionConfig
         ?$httpMethod=PATCH&updateMask.paths=license_check   {"3":{"1":true}}
  then the browser opens /app/<appId>/app-dashboard, whose first app request is
  4. GET  /apps/<appId>/setup   — this tool polls it until 200 before returning.

createAppV2 fields (CreateAppRequest in the console JS): 1 developerId · 2 title ·
3 defaultLanguageCode · 4 appType · 5 paid · 6 appMeetsGuidelines ·
7 usLawCompliant · 8 appClass (never sent by the form) ·
9 platformDistributionSettings {1 android, 2 windows} · 11 packageName.

Only the App + Free shape was captured, so that is the only shape this tool sends:
field 4 = 1 (App) and field 5 = false (Free), fixed in build_body. The Game value
of field 4 was never observed, so there is no --game/--paid here — inventing one
would put a guessed enum on a create that cannot be undone. To add them, capture a
real Game or Paid create with `python -m playconsole.capture` first.

Field 11 is REQUIRED: an app created without it ("mirror testing app",
4972052006335742824) answers call 4 with 400 INVALID_ARGUMENT, which the console
shows as "An unexpected error has occurred. Please try again. (<code>)".

Why inside the browser: the calls are authenticated by the first-party cookie jar
plus SAPISIDHASH = sha1("<ms> <SAPISID cookie> https://play.google.com"). Running
fetch() in a play.google.com tab lets Chrome attach the real cookies and Origin;
nothing leaves the browser. No leafblower/attestation token is part of these calls.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import secrets

from . import quota_guard
from .cdp import Cdp, CdpError
from .config import Config

_CONSOLE_URL = "https://play.google.com/console"
_API_BASE = "https://playconsoleapps-pa.clients6.google.com/v1/developers/{dev}"
_API_KEY = "AIzaSyBAha_rcoO_aGsmiR5fWbNfdOjqT0gXwbk"   # public Play Console web key
_LOGIN_HOST = "accounts.google.com"


class PlayConsoleError(RuntimeError):
    pass


class SessionExpired(PlayConsoleError):
    """No signed-in Play Console tab — a human login is required."""


class SetupIncomplete(PlayConsoleError):
    """The app record WAS created (app_id is set), but Play App Signing, Play
    Integrity, or the dashboard readiness check did not succeed in time. Carries the
    id so it is never lost — callers must not retry the create (that makes a
    second app)."""
    def __init__(self, app_id: str, message: str):
        super().__init__(message)
        self.app_id = app_id


class PackageUnavailable(PlayConsoleError):
    """The console's own availability check refused the package; nothing was created."""


class QuotaCooldown(PlayConsoleError):
    """Refused locally, BEFORE touching Chrome or Google: this account has hit one of
    the two quota rules in quota_guard.py (5 creates per 24h, or a 7-day lockout after
    a 429), so attempting now would only earn a server 429 and lengthen the window.
    Carries the seconds to wait. Bypass with force=True."""
    def __init__(self, wait_seconds: float, reason: str):
        self.wait_seconds = wait_seconds
        super().__init__(
            f"skipping create — {reason}. Wait {quota_guard._fmt(wait_seconds)}, "
            f"until {quota_guard.clear_at(wait_seconds)}. createAppV2 is rate-limited "
            f"per account on Google's servers; attempting now would just get HTTP 429. "
            f"Pass --force if you know the quota has already reset.")


# Android applicationId rules: two or more dot-separated segments, each starting
# with a letter and containing only letters, digits and underscores.
_PACKAGE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+")


def validate_package(package: str | None) -> str:
    """Return the stripped package name, or raise PlayConsoleError if it is missing
    or not a valid Android package name. Runs before any Chrome/Google contact."""
    package = (package or "").strip()
    if not package:
        raise PlayConsoleError(
            "a package name is required — pass --package com.example.app or set "
            "PLAY_APP_PACKAGE in .env. Creating an app without one leaves it in a state "
            "the Play Console dashboard cannot load (\"An unexpected error has "
            "occurred\").")
    if len(package) > _PACKAGE_MAX:
        raise PlayConsoleError(
            f"package name is {len(package)} characters; the console allows {_PACKAGE_MAX}")
    if not _PACKAGE_RE.fullmatch(package):
        raise PlayConsoleError(
            f"invalid package name {package!r}: use two or more dot-separated "
            f"segments, each starting with a letter and containing only letters, "
            f"digits and underscores (e.g. com.example.app)")
    return package


_APP_NAME_MAX = 30        # the create form's counter: "0 / 30"
_PACKAGE_MAX = 150        # the create form's counter: "0 / 150"
_AVAILABLE = {1: "available", 2: "available (owned on Android)"}
_UNAVAILABLE = {3: "available on Google Play but not on Android",
                4: "already in use"}


def validate_app_name(app_name: str | None) -> str:
    name = (app_name or "").strip()
    if not name:
        raise PlayConsoleError("app_name is required")
    if len(name) > _APP_NAME_MAX:
        raise PlayConsoleError(
            f"app name is {len(name)} characters; the console allows {_APP_NAME_MAX}")
    return name


def build_body(cfg: Config, *, app_name: str, language: str, package: str) -> dict:
    """The captured createAppV2 body. 4=1 (App) and 5=false (Free) are fixed — see
    the module docstring for why there is no Game/Paid variant."""
    return {"1": {"1": cfg.developer_id}, "2": validate_app_name(app_name), "3": language,
            "4": 1, "5": False, "6": True, "7": True, "9": {"1": True},
            "11": validate_package(package)}


# Runs in the page: calls 0-4 from the module docstring, in order, with a fresh
# SAPISIDHASH per call and auth + key in the $httpHeaders query param exactly as the
# console sends them. Returns {ok, appId?, signedOut?, steps:[{name,status,ok,body}]}
# — never the cookie or the hash. The whole run is bounded by budgetMs (each fetch is
# aborted at the deadline; retries/polls stop before it), so it always returns, and
# progress is mirrored into window.__playconsoleCreate so the caller can still read
# the app id if the evaluate itself times out.
_CREATE_JS = r"""
(async ({base, apiKey, sessionId, payload, readyTries, budgetMs}) => {
  const deadline = Date.now() + budgetMs;
  const left = () => deadline - Date.now();
  const progress = window.__playconsoleCreate = {appId: null, steps: []};
  const jar = document.cookie.split('; ');
  const cookie = jar.find(x => x.startsWith('SAPISID='))
              || jar.find(x => x.startsWith('__Secure-3PAPISID='));
  if (!cookie) return {ok: false, signedOut: true, steps: [],
                      error: 'no SAPISID cookie in this tab'};
  const sapisid = cookie.slice(cookie.indexOf('=') + 1);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const once = async (path, body, extraQuery, method) => {
    const ts = Date.now();
    const digest = await crypto.subtle.digest('SHA-1',
        new TextEncoder().encode(ts + ' ' + sapisid + ' https://play.google.com'));
    const hash = Array.from(new Uint8Array(digest))
        .map(b => b.toString(16).padStart(2, '0')).join('');
    const headerLines = [
      'Content-Type:application/json+protobuf',
      'X-Goog-AuthUser:0',
      'Authorization:SAPISIDHASH ' + ts + '_' + hash,
      'X-Goog-Api-Key:' + apiKey,
      'X-Play-Console-Session-Id:' + sessionId,
    ];
    const url = path + '?%24httpHeaders='
        + encodeURIComponent(headerLines.join('\r\n') + '\r\n') + (extraQuery || '');
    const init = method === 'GET'
      ? {method: 'GET', credentials: 'include'}
      : {method: 'POST', credentials: 'include',
         headers: {'Content-Type': 'text/plain;charset=UTF-8'}, body: JSON.stringify(body)};
    if (left() <= 0) return {status: 0, ok: false, text: 'time budget exhausted before this call'};
    try {
      const resp = await fetch(url, {...init, signal: AbortSignal.timeout(left())});
      return {status: resp.status, ok: resp.ok, text: (await resp.text()).slice(0, 2000)};
    } catch (e) {
      return {status: 0, ok: false, text: 'request failed: ' + e};
    }
  };
  // retries: only for idempotent steps (signing, integrity). createAppV2 uses 0 —
  // it is NOT idempotent, so a retry would risk a duplicate app. 429/5xx are the
  // transient cases (rate limit / server), retried with linear backoff.
  const post = async (path, body, extraQuery, retries) => {
    let r;
    for (let i = 0; i <= retries; i++) {
      r = await once(path, body, extraQuery);
      if (r.ok || (r.status !== 429 && r.status < 500)) return r;
      if (i < retries && left() > 1500 * (i + 1)) await sleep(1500 * (i + 1));
      else break;
    }
    return r;
  };
  const dev = payload['1']['1'];
  const steps = progress.steps;
  try {
    // 0. the form's "Check availability" — create only on 1 or 2, like the form.
    const pc = await once(base + ':checkPackageNameAvailability', null,
        '&packageName=' + encodeURIComponent(payload['11']), 'GET');
    let availability = null;
    try { availability = JSON.parse(pc.text)[1] ?? null; } catch (e) {}
    steps.push({name: 'packageCheck', status: pc.status, ok: pc.ok, body: pc.text,
                availability});
    if (!pc.ok || !(availability === 1 || availability === 2)) return {ok: false, steps};

    const c = await post(base + ':createAppV2', payload, '', 0);
    steps.push({name: 'createAppV2', status: c.status, ok: c.ok, body: c.text});
    if (!c.ok) return {ok: false, steps};
    let appId = null;
    try { appId = JSON.parse(c.text)[1][2][1] || null; } catch (e) {}
    if (!appId) return {ok: false, appId: null, steps};
    progress.appId = appId;

    const s = await post(base + '/apps/' + appId + '/appSigning:autoEnrollNewApp',
        {'1': {'1': {'1': dev}, '2': {'1': appId}}}, '', 4);
    steps.push({name: 'appSigning', status: s.status, ok: s.ok, body: s.text});

    const g = await post(base + '/apps/' + appId + '/appIntegrityProtectionConfig',
        {'3': {'1': true}}, '&%24httpMethod=PATCH&updateMask.paths=license_check', 4);
    steps.push({name: 'appIntegrity', status: g.status, ok: g.ok, body: g.text});

    // Readiness: the dashboard's first app-specific load is GET apps/<id>/setup, and
    // the console shows "An unexpected error has occurred" when it fails. Poll it
    // until 200 so the caller only moves on once the app's dashboard can load.
    let r;
    for (let i = 0; i < readyTries; i++) {
      r = await once(base + '/apps/' + appId + '/setup', null, '', 'GET');
      if (r.ok || left() < 2500) break;
      if (i < readyTries - 1) await sleep(2000);
    }
    steps.push({name: 'ready', status: r.status, ok: r.ok, body: r.text});

    return {ok: s.ok && g.ok && r.ok, appId, steps};
  } catch (e) {
    return {ok: false, steps, error: (e && e.stack) ? e.stack : String(e)};
  }
})(__ARGS__)
"""


# Generic in-page runner for the console's other endpoints (app_content.py): the
# same SAPISIDHASH + $httpHeaders auth as _CREATE_JS, one fetch per call, in
# order. calls: [{method, url, body, query}]; returns [[status, text], ...].
# Bounded by budgetMs like the create; never returns the cookie or the hash.
_RPC_JS = r"""
(async ({apiKey, sessionId, calls, budgetMs}) => {
  const deadline = Date.now() + budgetMs;
  const jar = document.cookie.split('; ');
  const cookie = jar.find(x => x.startsWith('SAPISID='))
              || jar.find(x => x.startsWith('__Secure-3PAPISID='));
  if (!cookie) return {signedOut: true, results: []};
  const sapisid = cookie.slice(cookie.indexOf('=') + 1);
  const results = [];
  for (const c of calls) {
    const ts = Date.now();
    const digest = await crypto.subtle.digest('SHA-1',
        new TextEncoder().encode(ts + ' ' + sapisid + ' https://play.google.com'));
    const hash = Array.from(new Uint8Array(digest))
        .map(b => b.toString(16).padStart(2, '0')).join('');
    const headerLines = [
      'Content-Type:application/json+protobuf',
      'X-Goog-AuthUser:0',
      'Authorization:SAPISIDHASH ' + ts + '_' + hash,
      'X-Goog-Api-Key:' + apiKey,
      'X-Play-Console-Session-Id:' + sessionId,
    ];
    const url = c.url + '?%24httpHeaders='
        + encodeURIComponent(headerLines.join('\r\n') + '\r\n') + (c.query || '');
    const init = c.method === 'GET'
      ? {method: 'GET', credentials: 'include'}
      : {method: 'POST', credentials: 'include',
         headers: {'Content-Type': 'text/plain;charset=UTF-8'}, body: JSON.stringify(c.body)};
    const left = deadline - Date.now();
    if (left <= 0) { results.push([0, 'time budget exhausted before this call']); continue; }
    try {
      const resp = await fetch(url, {...init, signal: AbortSignal.timeout(left)});
      results.push([resp.status, (await resp.text()).slice(0, 200000)]);
    } catch (e) {
      results.push([0, 'request failed: ' + e]);
    }
  }
  return {signedOut: false, results};
})(__ARGS__)
"""


async def console_rpc(cfg: Config, calls: list[dict], *, timeout: float | None = None
                      ) -> list[tuple[int, str]]:
    """Run console API calls inside a dedicated signed-in Play Console tab.

    calls: [{"method": "GET"|"POST", "url": full url without $httpHeaders,
             "body": json-able or None, "query": "&extra=params" or ""}].
    Returns [(http status, response text)] in order; status 0 = not sent/failed.
    Raises SessionExpired if Chrome is not signed in."""
    budget = timeout if timeout is not None else cfg.create_timeout
    cdp = await Cdp.connect(cfg)
    tab: dict | None = None
    try:
        tab = await _open_console_tab(cdp, cfg)
        args = {"apiKey": _API_KEY, "sessionId": tab["console_session"], "calls": calls,
                "budgetMs": int(budget * 1000)}
        try:
            res = await cdp.send("Runtime.evaluate", {
                "expression": _RPC_JS.replace("__ARGS__", json.dumps(args)),
                "awaitPromise": True, "returnByValue": True},
                tab["cdp_session"], timeout=budget + 15)
        except asyncio.TimeoutError:
            raise PlayConsoleError(f"console calls did not return within {budget + 15:.0f}s "
                                   f"(PLAY_CREATE_TIMEOUT)") from None
        if "exceptionDetails" in res:
            det = res["exceptionDetails"]
            raise PlayConsoleError("console call raised in the page: "
                                   + (det.get("exception", {}).get("description") or det.get("text") or str(det)))
        value = res["result"]["value"]
        if value.get("signedOut"):
            raise SessionExpired(
                f"session login required — the Play Console tab has no SAPISID cookie. Sign in "
                f"at {_CONSOLE_URL} in that browser, then re-run.")
        return [(int(st), txt) for st, txt in value["results"]]
    finally:
        await _close_tab(cdp, tab["target_id"] if tab else None)
        await cdp.close()


async def create_app_direct(cfg: Config, *, app_name: str, language: str | None = None,
                            package: str | None = None, force: bool = False) -> str:
    """Create the app via createAppV2 in a signed-in Chrome tab; return its app id.

    The app is always App + Free (see build_body). Before Chrome is touched:
    name/package are validated (package defaults to cfg.package_name) and, unless
    force=True, the local quota guard is checked (QuotaCooldown). In the page: the
    package must pass the console's availability check (else PackageUnavailable,
    nothing created). Returns only after GET apps/<id>/setup answers 200 (up to
    cfg.ready_timeout)."""
    app_name = validate_app_name(app_name)
    language = language or cfg.default_language
    package = validate_package(package or cfg.package_name)

    if not force:
        wait, reason = quota_guard.check(cfg)
        if wait > 0:
            raise QuotaCooldown(wait, reason)

    cdp = await Cdp.connect(cfg)
    tab: dict | None = None
    try:
        tab = await _open_console_tab(cdp, cfg)
        payload = build_body(cfg, app_name=app_name, language=language,
                             package=package)
        budget = cfg.create_timeout + cfg.ready_timeout
        args = {"base": _API_BASE.format(dev=cfg.developer_id), "apiKey": _API_KEY,
                "sessionId": tab["console_session"], "payload": payload,
                "readyTries": max(1, math.ceil(cfg.ready_timeout / 2)),
                "budgetMs": int(budget * 1000)}
        # The page bounds itself to `budget`; the CDP wait adds a margin on top. On
        # timeout we CANNOT retry: createAppV2 is not idempotent, so a retry could
        # make a second app — report what the page recorded instead.
        try:
            res = await cdp.send("Runtime.evaluate", {
                "expression": _CREATE_JS.replace("__ARGS__", json.dumps(args)),
                "awaitPromise": True, "returnByValue": True},
                tab["cdp_session"], timeout=budget + 15)
        except CdpError as e:
            # e.g. "Inspected target navigated or closed": the tab went away while the
            # requests were in flight, so the create state is unknown.
            raise PlayConsoleError(
                f"the create call was interrupted ({e}). The app MAY have been created "
                f"— check the console app list before re-running (a blind re-run could "
                f"create a duplicate).") from None
        except asyncio.TimeoutError:
            partial = await _read_progress(cdp, tab["cdp_session"])
            if partial and partial.get("appId"):
                quota_guard.record(cfg, "ok")   # the create happened; it used quota
                raise SetupIncomplete(
                    partial["appId"],
                    f"app {partial['appId']} WAS created, but the follow-up steps did "
                    f"not finish within {budget + 15:.0f}s (completed: "
                    f"{[(s['name'], s['status']) for s in partial.get('steps', [])]}). "
                    f"Open its dashboard to check it; do NOT plain re-run (that makes "
                    f"a second app).") from None
            raise PlayConsoleError(
                f"the create call did not return within {budget + 15:.0f}s. "
                f"The app MAY have been created — check the console app list before "
                f"re-running (a blind re-run could create a duplicate). Raise the "
                f"timeout with PLAY_CREATE_TIMEOUT if your network is slow.") from None
        if "exceptionDetails" in res:
            det = res["exceptionDetails"]
            msg = (det.get("exception", {}).get("description")
                   or det.get("text") or str(det))
            raise PlayConsoleError(f"create call raised in the page: {msg}")
        value = res["result"]["value"]
        _record_outcome(cfg, value)
        return _result_app_id(value)
    finally:
        await _close_tab(cdp, tab["target_id"] if tab else None)
        await cdp.close()


async def _read_progress(cdp: Cdp, session: str) -> dict | None:
    """What the in-page create recorded so far (window.__playconsoleCreate), or None."""
    try:
        r = await cdp.send("Runtime.evaluate", {
            "expression": "JSON.stringify(window.__playconsoleCreate || null)",
            "returnByValue": True}, session, timeout=5)
        return json.loads(r["result"]["value"])
    except (CdpError, asyncio.TimeoutError, KeyError, TypeError, ValueError):
        return None


def _step(out: dict, name: str) -> dict | None:
    return next((s for s in out.get("steps", []) if s["name"] == name), None)


def _record_outcome(cfg: Config, out: dict) -> None:
    """Feed the createAppV2 result to the local cooldown guard. Only the create step
    matters: 'ok' consumed account quota, 429 means the window is hot. Signing/integrity
    outcomes and timeouts are intentionally not recorded (they don't change the create
    quota, and a timeout's create state is unknown)."""
    create = _step(out, "createAppV2")
    if not create:
        return
    if create.get("status") == 429:
        quota_guard.record(cfg, "429")
    elif create.get("ok"):
        quota_guard.record(cfg, "ok")


def _result_app_id(out: dict) -> str:
    """Turn the in-page result into an app id, or raise with the failing step.

    createAppV2 must succeed and return an id; the signing + integrity setup that the
    form runs afterward must also succeed, or the app is left with fields missing (no
    Play App Signing key, no Play Integrity). If setup fails after the app exists, the
    error names the created id so it is not lost."""
    if out.get("signedOut"):
        raise SessionExpired(
            "session login required — the Play Console tab has no SAPISID cookie, so "
            "this Chrome is not signed in to Google. Sign in at "
            f"{_CONSOLE_URL} in that browser, then re-run.")
    check = _step(out, "packageCheck")
    if check is not None and not (check["ok"] and check.get("availability") in _AVAILABLE):
        if check["ok"] and check.get("availability") in _UNAVAILABLE:
            raise PackageUnavailable(
                f"package name is {_UNAVAILABLE[check['availability']]} (Play Console "
                f"availability {check['availability']}); nothing was created. Pick a "
                f"different package name.")
        raise PackageUnavailable(
            f"the console's package availability check failed (HTTP "
            f"{check['status']}: {check['body']}); nothing was created.")
    create = _step(out, "createAppV2")
    if not create or not create["ok"]:
        raise PlayConsoleError(
            f"createAppV2 failed (HTTP {create['status'] if create else '?'}): "
            f"{out.get('error') or (create or {}).get('body')}")
    app_id = out.get("appId")
    if not app_id:
        raise PlayConsoleError(
            f"createAppV2 returned HTTP {create['status']} but no app id was in the "
            f"response: {create['body']!r}")
    for name, label in (("appSigning", "Play App Signing enrolment"),
                        ("appIntegrity", "Play Integrity config")):
        s = _step(out, name)
        if s is None or not s["ok"]:
            raise SetupIncomplete(
                app_id,
                f"app {app_id} was created, but {label} did not complete "
                f"(HTTP {s['status'] if s else 'not attempted'}: "
                f"{out.get('error') or (s or {}).get('body')}). The app EXISTS; finish "
                f"{label} on the app's pages in the console, or delete the app and "
                f"create it again. Do NOT plain re-run — that makes a second app.")
    ready = _step(out, "ready")
    if ready is None or not ready["ok"]:
        raise SetupIncomplete(
            app_id,
            f"app {app_id} was created and set up, but its dashboard data "
            f"(GET apps/{app_id}/setup) still returned HTTP "
            f"{ready['status'] if ready else 'not attempted'}: "
            f"{(ready or {}).get('body') or out.get('error')}. The console will show "
            f"\"An unexpected error has occurred\" on this app until that call "
            f"succeeds. Re-check later with the dashboard link; do NOT plain re-run "
            f"(that makes a second app).")
    return app_id


def dashboard_url(cfg: Config, app_id: str) -> str:
    """The page the console form navigates to after a successful create."""
    return f"{_CONSOLE_URL}/u/0/developers/{cfg.developer_id}/app/{app_id}/app-dashboard"


async def _open_console_tab(cdp: Cdp, cfg: Config) -> dict:
    """Open a DEDICATED Play Console tab to run the calls in; the caller closes it.

    Never borrows an open console tab: a person (or another session) using that tab
    can submit a form or navigate while our requests are in flight, which kills the
    evaluate ("Inspected target navigated or closed") after createAppV2 may already
    have succeeded — observed 2026-09-17. If anything fails before the tab is handed
    back, the tab is closed here so it is never left open.

    Raises SessionExpired if the tab lands on the Google login page. Returns the
    attached cdp session + a fresh X-Play-Console-Session-Id (a per-page-load client
    trace id, 8 hex chars, which the server takes as-is)."""
    # background=True: the tab is created WITHOUT being activated, so it never takes
    # focus or shows the console loading in front of the operator. It has to stay a
    # real tab of the signed-in profile (that is where the cookies live), so headless
    # is not an option — unfocused is.
    target_id = (await cdp.send("Target.createTarget", {
        "url": f"{_CONSOLE_URL}/u/0/developers/{cfg.developer_id}/app-list",
        "background": True}))["targetId"]
    try:
        cdp_session = (await cdp.send("Target.attachToTarget",
                                      {"targetId": target_id, "flatten": True}))["sessionId"]
        url = await _wait_console_page(cdp, cdp_session)
        if _LOGIN_HOST in url:
            raise SessionExpired(
                f"session login required — the Chrome behind the relay is not signed "
                f"in to the Play Console. Sign in at {_CONSOLE_URL} in that browser, "
                f"then re-run.")
        if not url.startswith(_CONSOLE_URL):
            raise PlayConsoleError(
                f"the Play Console tab did not finish loading (last URL: {url or '?'})")
    except BaseException:
        await _close_tab(cdp, target_id)
        raise
    return {"target_id": target_id, "cdp_session": cdp_session,
            "console_session": secrets.token_hex(4).upper()}


_PAGE_STATE_JS = r"""
(() => {
  let ck = false; try { void document.cookie; ck = true; } catch (e) {}
  return [location.href, document.readyState, ck].join('|');
})()"""


async def _wait_console_page(cdp: Cdp, session: str, timeout: float = 30.0) -> str:
    """Wait until the tab shows a fully loaded play.google.com/console document whose
    cookie is readable, or the Google login page; return that URL (or the last URL
    seen on timeout).

    A new tab first holds about:blank (document.cookie throws there) and swaps
    documents while loading, when Runtime.evaluate can fail with "Cannot find
    default execution context" — both mean "not yet", so keep polling."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    href = ""
    while True:
        try:
            r = await cdp.send("Runtime.evaluate",
                               {"expression": _PAGE_STATE_JS, "returnByValue": True},
                               session, timeout=5)
            href, state, ck = r["result"]["value"].split("|")
            if _LOGIN_HOST in href:
                return href
            if href.startswith(_CONSOLE_URL) and state == "complete" and ck == "true":
                return href
        except (CdpError, asyncio.TimeoutError, KeyError, ValueError):
            pass
        if loop.time() > deadline:
            return href
        await asyncio.sleep(0.3)


async def _close_tab(cdp: Cdp, target_id: str | None) -> None:
    if not target_id or cdp.closed:
        return
    try:
        await cdp.send("Target.closeTarget", {"targetId": target_id})
    except CdpError:
        pass
