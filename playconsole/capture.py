"""Record real Play Console network traffic from your own Chrome, once — for
create-app, or for any App-content declaration whose write is not yet wired.

    python -m playconsole.capture                       # create app
    python -m playconsole.capture --label advertising_id \
        --action "open App content -> Advertising ID, make your selection, Save"

Attaches to your running Chrome over ONE raw CDP WebSocket (no nodriver), watches
only tabs on play.google.com/console, and records every non-GET request plus every
leafblower call — URL, method, headers, body, status, response body. You perform the
action yourself (a declaration save has no create, so recording runs until Ctrl+C);
create-app stops ~5s after a tab reaches /app/<id>/. Writes
secrets/captures/<label>_<ts>.json.

Cookie / Authorization / Set-Cookie values — including the Authorization that
Play Console puts inside the URL's $httpHeaders parameter — are replaced by
<redacted len=N>, so the file shows WHICH headers are sent without containing your
session. Your other tabs are never attached, and no tab or window is opened,
closed, or changed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

from .cdp import Cdp, CdpError
from .config import Config, load_config

_APP_ID_IN_URL = re.compile(r"/app/(\d+)/")
_CONSOLE_PREFIX = "https://play.google.com/console"
_REDACT_HEADERS = {"cookie", "authorization", "set-cookie", "x-goog-authuser-token"}
_URL_AUTH = re.compile(r"(Authorization(?::|%3A))(.*?)(?=%0A|\n|&|$)", re.I)
_MAX_BODY = 400_000
_GRACE_AFTER_CREATE = 5.0

CaptureError = CdpError


def _redact_url(url: str) -> str:
    return _URL_AUTH.sub(lambda m: f"{m.group(1)}<redacted>", url)


def _redact(headers: dict | None) -> dict:
    # :path (HTTP/2 wire headers) repeats the URL, so URL auth is scrubbed too.
    return {k: (f"<redacted len={len(str(v))}>" if k.lower() in _REDACT_HEADERS
                else _redact_url(v) if isinstance(v, str) else v)
            for k, v in (headers or {}).items()}


def _interesting(method: str, url: str) -> bool:
    return "leafblower" in url or method not in ("GET", "OPTIONS", "HEAD")


class Recorder:
    def __init__(self, cdp: Cdp):
        self.cdp = cdp
        self.entries: dict[str, dict] = {}
        self.order: list[str] = []
        self.sessions: dict[str, str] = {}      # sessionId -> targetId (top-level tabs)
        self.attached_targets: set[str] = set()
        self.created_app_id: str | None = None
        self.created_at: float | None = None
        self.saw_leafblower_post = False
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, coro):
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._done)

    def _done(self, t: asyncio.Task):
        self._tasks.discard(t)
        if not t.cancelled() and t.exception():
            print(f"  (capture warning: {t.exception()})", file=sys.stderr, flush=True)

    async def attach_tab(self, target_id: str):
        if target_id in self.attached_targets:
            return
        self.attached_targets.add(target_id)
        res = await self.cdp.send("Target.attachToTarget",
                                  {"targetId": target_id, "flatten": True})
        sid = res["sessionId"]
        self.sessions[sid] = target_id
        await self._enable(sid)
        await self.cdp.send("Page.enable", session=sid)  # SPA route changes → /app/<id>/

    async def _enable(self, sid: str):
        await self.cdp.send("Network.enable", {"maxPostDataSize": _MAX_BODY}, sid)
        # Also capture iframes/workers the tab spawns (the attestation JS may run there).
        try:
            await self.cdp.send("Target.setAutoAttach", {
                "autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True}, sid)
        except CaptureError:
            pass  # some worker targets do not support auto-attach

    def _check_created(self, url: str):
        # Only after a leafblower POST, so opening an EXISTING app doesn't end it.
        m = _APP_ID_IN_URL.search(url)
        if m and self.saw_leafblower_post and self.created_app_id is None:
            self.created_app_id, self.created_at = m.group(1), time.monotonic()
            print(f"\n>>> tab reached /app/{m.group(1)}/ — finishing in "
                  f"{_GRACE_AFTER_CREATE:.0f}s", flush=True)

    def on_event(self, msg: dict):
        method, p, sid = msg.get("method"), msg.get("params", {}), msg.get("sessionId")
        if method in ("Target.targetCreated", "Target.targetInfoChanged"):
            info = p["targetInfo"]
            if info["type"] == "page" and info["url"].startswith(_CONSOLE_PREFIX):
                self._spawn(self.attach_tab(info["targetId"]))
                self._check_created(info["url"])
        elif method == "Page.navigatedWithinDocument" and sid in self.sessions:
            self._check_created(p.get("url", ""))
        elif method == "Page.frameNavigated" and sid in self.sessions:
            if not p["frame"].get("parentId"):
                self._check_created(p["frame"].get("url", ""))
        elif method == "Target.attachedToTarget" and sid:
            self._spawn(self._enable(p["sessionId"]))
        elif method == "Network.requestWillBeSent":
            req = p["request"]
            if not _interesting(req["method"], req["url"]):
                return
            if "leafblower" in req["url"] and req["method"] == "POST":
                self.saw_leafblower_post = True
            key = f"{sid}:{p['requestId']}"
            if key not in self.entries:
                self.order.append(key)
            self.entries[key] = {
                "t": round(time.time(), 3), "method": req["method"],
                "url": _redact_url(req["url"]),
                "request_headers": _redact(req.get("headers")),
                "post_data": req.get("postData"),
                "has_post_data": req.get("hasPostData", False),
                "initiator": p.get("initiator", {}).get("type"),
                "resource_type": p.get("type"),
            }
            print(f"  {req['method']:6} {req['url'].split('?')[0][:140]}", flush=True)
            if req.get("hasPostData") and not req.get("postData"):
                self._spawn(self._fetch_post_data(sid, p["requestId"], key))
        elif method == "Network.requestWillBeSentExtraInfo":
            e = self.entries.get(f"{sid}:{p['requestId']}")
            if e is not None:
                e["request_headers_wire"] = _redact(p.get("headers"))
        elif method == "Network.responseReceived":
            e = self.entries.get(f"{sid}:{p['requestId']}")
            if e is not None:
                r = p["response"]
                e["status"] = r.get("status")
                e["response_headers"] = _redact(r.get("headers"))
                e["mime_type"] = r.get("mimeType")
        elif method == "Network.loadingFinished":
            key = f"{sid}:{p['requestId']}"
            if key in self.entries:
                self._spawn(self._fetch_body(sid, p["requestId"], key))
        elif method == "Network.loadingFailed":
            e = self.entries.get(f"{sid}:{p['requestId']}")
            if e is not None:
                e["failed"] = p.get("errorText")

    async def _fetch_post_data(self, sid, rid, key):
        try:
            res = await self.cdp.send("Network.getRequestPostData", {"requestId": rid}, sid)
            self.entries[key]["post_data"] = res.get("postData")
        except (CaptureError, asyncio.TimeoutError) as e:
            self.entries[key]["post_data_error"] = str(e)

    async def _fetch_body(self, sid, rid, key):
        try:
            res = await self.cdp.send("Network.getResponseBody", {"requestId": rid}, sid)
            body = res.get("body", "")
            self.entries[key]["response_body_base64"] = res.get("base64Encoded", False)
            self.entries[key]["response_body"] = body[:_MAX_BODY]
            if len(body) > _MAX_BODY:
                self.entries[key]["response_body_truncated_from"] = len(body)
        except (CaptureError, asyncio.TimeoutError) as e:
            self.entries[key]["response_body_error"] = str(e)

    async def drain(self):
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=10)


async def run(cfg: Config, out_dir: Path, max_minutes: float, label: str = "create_app",
              action: str | None = None) -> Path:
    cdp = await Cdp.connect(cfg)
    rec = Recorder(cdp)
    cdp.on_event = rec.on_event
    try:
        version = await cdp.send("Browser.getVersion")
        print(f"Attached to {version.get('product')}.", file=sys.stderr, flush=True)
        await cdp.send("Target.setDiscoverTargets", {"discover": True})
        tabs = [t for t in (await cdp.send("Target.getTargets"))["targetInfos"]
                if t["type"] == "page" and t["url"].startswith(_CONSOLE_PREFIX)]
        for t in tabs:
            await rec.attach_tab(t["targetId"])
        todo = action or ("open Create app, fill it in, and click 'Create app'")
        print(f"\nWatching {len(tabs)} Play Console tab(s) (new ones are picked up "
              f"automatically).\nNow, in Chrome: {todo}, then press Ctrl+C to stop.\n",
              flush=True)

        deadline = time.monotonic() + max_minutes * 60
        # Only a create-app capture ends on its own: opening any EXISTING app's page
        # also fires a leafblower POST then reaches /app/<id>/, which would stop a
        # declaration capture seconds before its Save is clicked.
        stop_on_create = label == "create_app"
        while time.monotonic() < deadline and not cdp.closed:
            if (stop_on_create and rec.created_at
                    and time.monotonic() - rec.created_at >= _GRACE_AFTER_CREATE):
                break
            await asyncio.sleep(0.25)
        if cdp.closed:
            print("Chrome closed the debugging connection; saving what was recorded.",
                  file=sys.stderr)
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopped; saving.", file=sys.stderr)
    finally:
        if not cdp.closed:
            await rec.drain()
            for sid in list(rec.sessions):
                try:
                    await cdp.send("Target.detachFromTarget", {"sessionId": sid}, timeout=3)
                except (CaptureError, asyncio.TimeoutError):
                    pass
        await cdp.close()

    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{label}_{int(time.time())}.json"
    path.write_text(json.dumps({
        "created_app_id": rec.created_app_id,
        "requests": [rec.entries[k] for k in rec.order],
    }, indent=2))
    return path


def main() -> None:
    p = argparse.ArgumentParser(
        prog="playconsole.capture",
        description="Record the create-app network traffic from your own Chrome.")
    p.add_argument("--env", default=".env", help="path to the .env file")
    p.add_argument("--out", default="secrets/captures", help="output directory")
    p.add_argument("--max-minutes", type=float, default=15.0,
                   help="stop after this long even if you never press Ctrl+C")
    p.add_argument("--label", default="create_app",
                   help="names the output file <label>_<ts>.json (e.g. advertising_id)")
    p.add_argument("--action", default=None,
                   help="what to do in the console, printed as the instruction (e.g. "
                        "\"open App content -> Advertising ID, make your selection, Save\")")
    a = p.parse_args()
    cfg = load_config(a.env)
    try:
        path = asyncio.run(run(cfg, Path(a.out), a.max_minutes, a.label, a.action))
    except CaptureError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    data = json.loads(path.read_text())
    print(f"\nSaved {len(data['requests'])} request(s) to {path}"
          + (f" — app {data['created_app_id']} created." if data["created_app_id"]
             else " — no /app/<id>/ navigation seen."))


if __name__ == "__main__":
    main()
