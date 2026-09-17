"""Create a Play Console app by calling createAppV2 directly — no form-filling.

Verified against a real create-app capture (secrets/captures/), reproduced here:

  POST https://playconsoleapps-pa.clients6.google.com
       /v1/developers/<developerId>:createAppV2
  body (application/json+protobuf, sent as text/plain):
    {"1":{"1":"<developerId>"},"2":"<app name>","3":"<lang>",
     "4":1,"5":false,"6":true,"7":true,"9":{"1":true},"11":"<package>"}
  response: {"1":{"1":{"1":"<developerId>"},"2":{"1":"<new app id>"}}}

Fields 4/5/6/7/9 are the App + Free + all-declarations combination captured from a
real create; Game and Paid were NOT captured, so this module refuses them rather
than guess (see FIELD NOTES below). Package name (field 11) was present in the
capture; Play binds the final package on first bundle upload, but the create form
sends it, so we do too when given.

WHY run it inside the browser instead of from Python: the request is authenticated
by SAPISIDHASH = sha1("<ms> <SAPISID cookie> https://play.google.com") plus the
full first-party cookie jar, and guarded by the same-origin checks Google's
front-end enforces. Issuing the fetch() from an open play.google.com/console tab
means Chrome attaches the exact cookies, Origin and browser headers it uses for the
real create — nothing is copied out, and the developer's session never leaves the
browser. No leafblower/attestation token is part of createAppV2 (the capture shows
leafblower runs on page load, not on the create call).

FIELD NOTES (from the capture, do not "fix" without a new capture):
  1  {"1": developerId}         2  app display name        3  BCP-47 language
  4  1  (App; Game unknown)     5  false (Free; Paid unknown)
  6  true, 7 true, 9 {"1":true} (the declaration checkboxes, all ticked)
  11 package name (optional)
"""
from __future__ import annotations

import asyncio
import json
import secrets

from . import quota_guard
from .cdp import Cdp, CdpError
from .config import Config

_CONSOLE_URL = "https://play.google.com/console"
_CONSOLE_PREFIX = "https://play.google.com/console"
_API_BASE = "https://playconsoleapps-pa.clients6.google.com/v1/developers/{dev}"
_API_KEY = "AIzaSyBAha_rcoO_aGsmiR5fWbNfdOjqT0gXwbk"   # public Play Console web key
_LOGIN_HOST = "accounts.google.com"


class PlayConsoleError(RuntimeError):
    pass


class SessionExpired(PlayConsoleError):
    """No signed-in Play Console tab — a human login is required."""


class SetupIncomplete(PlayConsoleError):
    """The app record WAS created (app_id is set), but a follow-up setup step
    (Play App Signing or Play Integrity) failed after retries. The app exists and is
    usable; only that step must be finished by hand in the console. Carries the id so
    it is never lost — callers should surface app_id, not treat this as a failed create."""
    def __init__(self, app_id: str, message: str):
        super().__init__(message)
        self.app_id = app_id


class QuotaCooldown(PlayConsoleError):
    """Refused locally, BEFORE touching Chrome or Google: this account is inside a
    createAppV2 cooldown (recent 429s and/or a just-made create), so attempting now
    would only earn another server 429 and lengthen the window. Carries the seconds
    to wait. Advisory — bypass with force=True. See quota_guard.py."""
    def __init__(self, wait_seconds: float, reason: str):
        self.wait_seconds = wait_seconds
        super().__init__(
            f"skipping create — this Google account is inside a createAppV2 "
            f"cooldown ({reason}). Wait ~{quota_guard._fmt(wait_seconds)} "
            f"(until {quota_guard.clear_at(wait_seconds)}) before the next attempt. "
            f"createAppV2 is rate-limited per account on Google's servers; "
            f"attempting now would just get HTTP 429 and refresh the window. "
            f"Pass --force if you know the quota has already reset.")


def build_body(cfg: Config, *, app_name: str, language: str, package: str | None) -> dict:
    body = {"1": {"1": cfg.developer_id}, "2": app_name, "3": language,
            "4": 1, "5": False, "6": True, "7": True, "9": {"1": True}}
    if package:
        body["11"] = package
    return body


# Runs in the page. Builds a fresh SAPISIDHASH per call from the SAPISID cookie,
# puts auth+key in the $httpHeaders query param exactly as the console does, and does
# the same 3 calls the form does after "Create app":
#   1. <base>:createAppV2                                  -> new app id       (POST)
#   2. <base>/apps/<id>/appSigning:autoEnrollNewApp        -> Play App Signing (POST)
#   3. <base>/apps/<id>/appIntegrityProtectionConfig       -> Play Integrity   (PATCH*)
# * call 3 is a PATCH tunnelled over POST via &$httpMethod=PATCH plus
#   &updateMask.paths=license_check — WITHOUT those two query params the server
#   misroutes the body (400 media_request_info.request_id). Steps 2-3 are what the
#   app is left MISSING if only createAppV2 runs. Returns {ok, appId?,
#   steps:[{name,status,ok,body}]} — never the cookie or the hash.
_CREATE_JS = r"""
(async ({base, apiKey, sessionId, payload}) => {
  const jar = document.cookie.split('; ');
  const cookie = jar.find(x => x.startsWith('SAPISID='))
              || jar.find(x => x.startsWith('__Secure-3PAPISID='));
  if (!cookie) return {ok: false, error: 'no SAPISID cookie in this tab'};
  const sapisid = cookie.slice(cookie.indexOf('=') + 1);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const once = async (path, body, extraQuery) => {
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
    const resp = await fetch(url, {method: 'POST', credentials: 'include',
      headers: {'Content-Type': 'text/plain;charset=UTF-8'}, body: JSON.stringify(body)});
    return {status: resp.status, ok: resp.ok, text: (await resp.text()).slice(0, 2000)};
  };
  // retries: only for idempotent steps (signing, integrity). createAppV2 uses 0 —
  // it is NOT idempotent, so a retry would risk a duplicate app. 429/5xx are the
  // transient cases (rate limit / server), retried with linear backoff.
  const post = async (path, body, extraQuery, retries) => {
    let r;
    for (let i = 0; i <= retries; i++) {
      r = await once(path, body, extraQuery);
      if (r.ok || (r.status !== 429 && r.status < 500)) return r;
      if (i < retries) await sleep(1500 * (i + 1));
    }
    return r;
  };
  const dev = payload['1']['1'];
  const steps = [];
  try {
    const c = await post(base + ':createAppV2', payload, '', 0);
    steps.push({name: 'createAppV2', status: c.status, ok: c.ok, body: c.text});
    if (!c.ok) return {ok: false, steps};
    let appId = null;
    try { appId = JSON.parse(c.text)[1][2][1] || null; } catch (e) {}
    if (!appId) return {ok: false, appId: null, steps};

    const s = await post(base + '/apps/' + appId + '/appSigning:autoEnrollNewApp',
        {'1': {'1': {'1': dev}, '2': {'1': appId}}}, '', 4);
    steps.push({name: 'appSigning', status: s.status, ok: s.ok, body: s.text});

    const g = await post(base + '/apps/' + appId + '/appIntegrityProtectionConfig',
        {'3': {'1': true}}, '&%24httpMethod=PATCH&updateMask.paths=license_check', 4);
    steps.push({name: 'appIntegrity', status: g.status, ok: g.ok, body: g.text});

    return {ok: s.ok && g.ok, appId, steps};
  } catch (e) {
    return {ok: false, steps, error: (e && e.stack) ? e.stack : String(e)};
  }
})(__ARGS__)
"""


async def create_app_direct(cfg: Config, *, app_name: str, language: str | None = None,
                            package: str | None = None, is_game: bool = False,
                            is_free: bool = True, force: bool = False) -> str:
    """Create the app via createAppV2 in a signed-in Chrome tab; return its app id.

    Unless force=True, refuses locally (QuotaCooldown) when the account is inside a
    recent-429 / recent-create cooldown, so a throttled attempt is not spent."""
    if not app_name or not app_name.strip():
        raise PlayConsoleError("app_name is required")
    if is_game or not is_free:
        raise PlayConsoleError(
            "only App + Free is supported: the createAppV2 fields for Game/Paid were "
            "not in the captured request, so sending them would be a guess. Re-capture "
            "a Game/Paid create (python -m playconsole.capture) to add them.")
    language = language or cfg.default_language

    if not force:
        wait, reason = quota_guard.check(cfg)
        if wait > 0:
            raise QuotaCooldown(wait, reason)

    cdp = await Cdp.connect(cfg)
    tab: dict | None = None
    try:
        tab = await _open_console_tab(cdp, cfg)
        payload = build_body(cfg, app_name=app_name.strip(), language=language,
                             package=package)
        args = {"base": _API_BASE.format(dev=cfg.developer_id), "apiKey": _API_KEY,
                "sessionId": tab["console_session"], "payload": payload}
        # The in-page step does 3 sequential fetches to Google, so give it a generous
        # timeout. On timeout we CANNOT retry: createAppV2 is not idempotent, so a
        # retry could make a second app — report that it may have been created.
        try:
            res = await cdp.send("Runtime.evaluate", {
                "expression": _CREATE_JS.replace("__ARGS__", json.dumps(args)),
                "awaitPromise": True, "returnByValue": True},
                tab["cdp_session"], timeout=cfg.create_timeout)
        except asyncio.TimeoutError:
            raise PlayConsoleError(
                f"the create call did not return within {cfg.create_timeout:.0f}s. "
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
                f"{out.get('error') or (s or {}).get('body')}). The app EXISTS and is "
                f"usable; finish {label} in the console (Release → Setup), or delete "
                f"the app and re-run. Do NOT plain re-run to fix this — that makes a "
                f"second app.")
    return app_id


async def _open_console_tab(cdp: Cdp, cfg: Config) -> dict:
    """Attach to a Play Console tab we can run the fetch in. Prefer an existing
    signed-in console tab (its document.cookie is readable, which is what the auth
    hash needs, and fetch does not navigate it); create one only if none is open.

    Raises SessionExpired if no usable console tab exists and a created one lands on
    the login page. Returns the attached cdp session + a fresh console session id
    (X-Play-Console-Session-Id is a per-page-load client trace id the server takes
    as-is; the capture showed a new 8-hex value each load)."""
    targets = (await cdp.send("Target.getTargets"))["targetInfos"]
    console = [t for t in targets if t["type"] == "page"
               and t["url"].startswith(_CONSOLE_PREFIX)]
    for t in console:
        cdp_session = (await cdp.send("Target.attachToTarget",
                                      {"targetId": t["targetId"], "flatten": True}))["sessionId"]
        if await _cookie_readable(cdp, cdp_session):
            return {"target_id": None, "cdp_session": cdp_session,   # not ours: don't close
                    "console_session": secrets.token_hex(4).upper()}
        await cdp.send("Target.detachFromTarget", {"sessionId": cdp_session})

    target = await cdp.send("Target.createTarget", {
        "url": _CONSOLE_URL + "/u/0/developers/" + cfg.developer_id + "/app-list"})
    target_id = target["targetId"]
    cdp_session = (await cdp.send("Target.attachToTarget",
                                  {"targetId": target_id, "flatten": True}))["sessionId"]
    await cdp.send("Page.enable", session=cdp_session)
    url = await _wait_cookie_ready(cdp, cdp_session)
    if _LOGIN_HOST in url:
        raise SessionExpired(
            f"session login required — the Chrome behind the relay is not signed in to "
            f"the Play Console. Sign in at {_CONSOLE_URL} in that browser, then re-run.")
    return {"target_id": target_id, "cdp_session": cdp_session,
            "console_session": secrets.token_hex(4).upper()}


async def _cookie_readable(cdp: Cdp, session: str) -> bool:
    r = await cdp.send("Runtime.evaluate", {
        "expression": "(() => { try { void document.cookie; return true; } "
                      "catch (e) { return false; } })()",
        "returnByValue": True}, session)
    return bool(r["result"]["value"])


async def _wait_cookie_ready(cdp: Cdp, session: str, timeout: float = 30.0) -> str:
    """Wait until the created tab's play.google.com document is loaded AND its
    cookie is readable (a transitional/opaque document denies document.cookie)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        r = await cdp.send("Runtime.evaluate", {"expression": r"""
            (() => {
              let ck = false; try { void document.cookie; ck = true; } catch (e) {}
              return [location.href, document.readyState, ck].join('|');
            })()""", "returnByValue": True}, session)
        href, state, ck = r["result"]["value"].split("|")
        if _LOGIN_HOST in href:
            return href
        if state == "complete" and ck == "true" and "/create-new-app" not in href:
            return href
        if asyncio.get_running_loop().time() > deadline:
            return href
        await asyncio.sleep(0.4)


async def _close_tab(cdp: Cdp, target_id: str | None) -> None:
    if not target_id or cdp.closed:
        return
    try:
        await cdp.send("Target.closeTarget", {"targetId": target_id})
    except CdpError:
        pass
