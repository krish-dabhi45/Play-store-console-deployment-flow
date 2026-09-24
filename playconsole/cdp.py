"""Chrome DevTools Protocol plumbing shared by every command.

Chrome's chrome://inspect remote-debugging toggle shows "Allow remote debugging?"
for EVERY new connection — Chrome's rule, not ours; nothing on our side can answer
or suppress it. So all commands go through ONE long-lived local relay
(cdp_relay.py): it holds the single approved connection, and later runs connect to
the relay instead of Chrome, so you click Allow once per Chrome session, not per
run. ensure_relay() starts it on demand.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websockets

from .config import Config

RELAY_STATE = Path("secrets/cdp_relay.json")   # {"pid", "port", "token"}
RELAY_LOG = Path("secrets/cdp_relay.log")


class CdpError(RuntimeError):
    pass


def port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def json_version(host: str, port: int, timeout: float = 0.5) -> dict | None:
    """GET /json/version, or None if the port doesn't serve it (the chrome://inspect
    toggle accepts TCP but 404s every /json/* endpoint)."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/json/version",
                                    timeout=timeout) as r:
            return json.loads(r.read()) if r.status == 200 else None
    except (OSError, ValueError):
        return None


def default_chrome_user_data_dir() -> Path | None:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Google" / "Chrome"
    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA")
        return Path(local) / "Google" / "Chrome" / "User Data" if local else None
    return home / ".config" / "google-chrome"


def discover_cdp_endpoints(cfg: Config) -> list[tuple[int, str]]:
    """(port, browser ws path) from DevToolsActivePort files — Chrome writes the
    port on line 1 and /devtools/browser/<id> on line 2 whenever remote debugging
    is on. Checks the dedicated profile and the OS-default Chrome profile."""
    found: list[tuple[int, str]] = []
    for d in (Path(cfg.chrome_profile_dir).expanduser(), default_chrome_user_data_dir()):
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


def chrome_ws_url(cfg: Config) -> str:
    """The real Chrome's browser WebSocket: the configured port, then the ports in
    DevToolsActivePort files. This tool never starts Chrome."""
    candidates = [(cfg.cdp_port, None)] if cfg.cdp_port else []
    candidates += discover_cdp_endpoints(cfg)
    for port, path in candidates:
        info = json_version(cfg.cdp_host, port)
        if info and info.get("webSocketDebuggerUrl"):
            return info["webSocketDebuggerUrl"]
        if path and port_open(cfg.cdp_host, port):
            return f"ws://{cfg.cdp_host}:{port}{path}"
    raise CdpError(
        "no Chrome with remote debugging found (checked PLAY_CDP_PORT and "
        "DevToolsActivePort files). Turn on chrome://inspect/#remote-debugging in "
        "your Chrome, or start Chrome with --remote-debugging-port=9222 and a "
        "non-default --user-data-dir (see GUIDE.md §3).")


def _relay_state() -> dict | None:
    try:
        return json.loads(RELAY_STATE.read_text())
    except (OSError, ValueError):
        return None


def relay_ws_url(cfg: Config) -> str | None:
    """The running relay's WebSocket URL, or None if no relay is up.

    Checks the PORT first, not the state file: the relay advertises its own token
    in /json/version, so a relay that is up is reusable even when its state file was
    deleted while the process kept running (e.g. secrets/ was wiped between runs).
    Without this, ensure_relay would see no state, spawn a SECOND relay, and that
    one dies binding the port the orphan still holds ('address already in use').
    The state file stays a fast-path fallback."""
    info = json_version("127.0.0.1", cfg.relay_port)
    advertised = (info or {}).get("webSocketDebuggerUrl", "")
    if advertised.startswith(f"ws://127.0.0.1:{cfg.relay_port}/devtools/browser/"):
        return advertised
    st = _relay_state()
    if st and st.get("port") == cfg.relay_port and json_version("127.0.0.1", cfg.relay_port):
        return f"ws://127.0.0.1:{cfg.relay_port}/devtools/browser/{st['token']}"
    return None


# DETACHED_PROCESS / CREATE_NEW_PROCESS_GROUP (Win32 process-creation flags); the
# subprocess module defines them on Windows only, so their values are spelled out.
_WIN_DETACHED_PROCESS = 0x00000008
_WIN_CREATE_NEW_PROCESS_GROUP = 0x00000200


def detached_popen_kwargs(os_name: str = os.name) -> dict:
    """Popen arguments that let the relay outlive the run that starts it — it holds
    the one approved Chrome connection, and if it dies the next run asks "Allow
    remote debugging?" again.

    POSIX: its own session, so the starting terminal's Ctrl+C and hangup do not
    reach it. Windows ignores start_new_session, and there Ctrl+C goes to every
    process in the console's process group and closing a console ends every process
    attached to it — so the relay gets its own process group and no console."""
    if os_name == "nt":
        return {"creationflags": _WIN_DETACHED_PROCESS | _WIN_CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def ensure_relay(cfg: Config) -> str:
    """Return the relay's WebSocket URL, starting the relay first if it is not
    running. Only a fresh start makes Chrome ask "Allow remote debugging?"."""
    url = relay_ws_url(cfg)
    if url:
        return url
    RELAY_LOG.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PLAY_RELAY_CFG=cfg.model_dump_json())
    with open(RELAY_LOG, "ab") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "playconsole.cdp_relay"], env=env,
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            close_fds=True, **detached_popen_kwargs())
    print("Connecting to your Chrome — if it shows 'Allow remote debugging?', click "
          f"Allow (waiting up to {cfg.approve_timeout:.0f}s). This is asked once; "
          "later runs reuse the connection.", file=sys.stderr, flush=True)
    deadline = time.monotonic() + cfg.approve_timeout + 10
    while time.monotonic() < deadline:
        url = relay_ws_url(cfg)
        if url:
            return url
        if proc.poll() is not None:
            tail = RELAY_LOG.read_text(errors="replace").strip().splitlines()[-3:]
            raise CdpError("the Chrome relay could not connect:\n  " + "\n  ".join(tail))
        time.sleep(0.25)
    proc.terminate()
    raise CdpError("timed out waiting for the Chrome relay to connect")


class Cdp:
    """Minimal async CDP client over one WebSocket; flat sessions via sessionId."""

    def __init__(self, ws):
        self.ws = ws
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self.on_event = None
        self._listener: asyncio.Task | None = None

    @classmethod
    async def connect(cls, cfg: Config) -> "Cdp":
        url = await asyncio.to_thread(ensure_relay, cfg)  # blocks up to approve_timeout
        ws = await websockets.connect(url, max_size=2**28, ping_interval=None,
                                      open_timeout=15)
        c = cls(ws)
        c._listener = asyncio.create_task(c._listen())
        return c

    @property
    def closed(self) -> bool:
        return self._listener is None or self._listener.done()

    async def send(self, method: str, params: dict | None = None,
                   session: str | None = None, timeout: float = 15.0) -> dict:
        mid = next(self._ids)
        msg = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        try:
            await self.ws.send(json.dumps(msg))
        except websockets.ConnectionClosed as e:
            raise CdpError(f"debugging connection closed ({e})") from e
        res = await asyncio.wait_for(fut, timeout)
        if "error" in res:
            raise CdpError(f"{method}: {res['error'].get('message')}")
        return res.get("result", {})

    async def _listen(self):
        reason = "debugging connection closed"
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                elif self.on_event:
                    self.on_event(msg)
        except websockets.ConnectionClosed as e:
            reason = f"{reason} ({e})"
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(CdpError(reason))

    async def close(self):
        if self._listener:
            self._listener.cancel()
        await self.ws.close()
