"""Local relay that holds ONE approved Chrome debugging connection and shares it.

Started on demand by cdp.ensure_relay() (you never need to run it by hand):
    python -m playconsole.cdp_relay          # normally spawned automatically
    python -m playconsole.cdp_relay --stop   # close it (Chrome forgets the approval)

It connects to Chrome once (the only time Chrome asks "Allow remote debugging?"),
then serves 127.0.0.1:<PLAY_RELAY_PORT>:
  - GET /json/version  → {"webSocketDebuggerUrl": ws://127.0.0.1:<port>/devtools/browser/<token>}
    so any CDP client that dials host:port works against it unchanged;
  - WebSocket at that URL → every client's CDP messages are multiplexed onto the
    one Chrome socket (ids remapped; session events routed to the client that owns
    the session; browser-level events broadcast).
Handshakes carrying an Origin header (i.e. from a web page) or a wrong token are
refused. When a client disconnects its sessions are detached; when Chrome drops
the connection the relay exits, so the next run asks for approval again.
"""
from __future__ import annotations

import argparse
import asyncio
import http
import itertools
import json
import os
import secrets
import signal
import sys

import websockets

from .cdp import RELAY_STATE, CdpError, chrome_ws_url, json_version
from .config import Config

_ATTACH_METHODS = {"Target.attachToTarget", "Target.attachToBrowserTarget"}


class Relay:
    def __init__(self, upstream, port: int, token: str, product: str):
        self.up = upstream
        self.port, self.token, self.product = port, token, product
        self._ids = itertools.count(1)
        self.pending: dict[int, tuple] = {}     # upstream id -> (client|None, client id, method)
        self.owner: dict[str, object] = {}      # sessionId -> client
        self.clients: set = set()

    def process_request(self, connection, request):
        if request.path.rstrip("/") == "/json/version":
            body = json.dumps({
                "Browser": self.product,
                "webSocketDebuggerUrl":
                    f"ws://127.0.0.1:{self.port}/devtools/browser/{self.token}"})
            resp = connection.respond(http.HTTPStatus.OK, body)
            del resp.headers["Content-Type"]
            resp.headers["Content-Type"] = "application/json"
            return resp
        if request.headers.get("Origin"):
            return connection.respond(http.HTTPStatus.FORBIDDEN, "origin not allowed\n")
        if request.path != f"/devtools/browser/{self.token}":
            return connection.respond(http.HTTPStatus.NOT_FOUND, "not found\n")
        return None

    async def _to_client(self, client, msg: dict):
        try:
            await client.send(json.dumps(msg))
        except websockets.ConnectionClosed:
            pass

    async def pump_upstream(self):
        async for raw in self.up:
            msg = json.loads(raw)
            if "id" in msg:
                client, cid, method = self.pending.pop(msg["id"], (None, None, None))
                if client is None:
                    continue
                if method in _ATTACH_METHODS and "result" in msg:
                    self.owner[msg["result"]["sessionId"]] = client
                msg["id"] = cid
                await self._to_client(client, msg)
                continue
            sid, method, p = msg.get("sessionId"), msg.get("method"), msg.get("params", {})
            if method == "Target.attachedToTarget" and sid in self.owner:
                self.owner[p["sessionId"]] = self.owner[sid]   # child of an owned session
            if sid is None:
                for c in list(self.clients):
                    await self._to_client(c, msg)
            elif sid in self.owner:
                await self._to_client(self.owner[sid], msg)
            if method == "Target.detachedFromTarget":
                self.owner.pop(p.get("sessionId"), None)

    async def handle(self, client):
        self.clients.add(client)
        try:
            async for raw in client:
                msg = json.loads(raw)
                up_id = next(self._ids)
                self.pending[up_id] = (client, msg.get("id"), msg.get("method"))
                msg["id"] = up_id
                await self.up.send(json.dumps(msg))
        except websockets.ConnectionClosed:
            pass
        finally:
            self.clients.discard(client)
            for up_id, (c, _, _) in list(self.pending.items()):
                if c is client:
                    del self.pending[up_id]
            for sid, c in list(self.owner.items()):
                if c is client:
                    del self.owner[sid]
                    up_id = next(self._ids)
                    self.pending[up_id] = (None, None, None)
                    try:
                        await self.up.send(json.dumps({
                            "id": up_id, "method": "Target.detachFromTarget",
                            "params": {"sessionId": sid}}))
                    except websockets.ConnectionClosed:
                        pass


def install_stop_signals(loop, stop) -> bool:
    """Let SIGTERM (sent by --stop) and SIGINT end the relay cleanly: state file
    removed, Chrome socket closed.

    asyncio implements add_signal_handler on POSIX only; on Windows it raises
    NotImplementedError. Called unguarded, that killed the relay right after Chrome's
    "Allow" — the approved connection died with it, so every run asked again. On
    Windows --stop ends the process itself and removes the state file (_stop).
    Returns whether the handlers were installed."""
    def request_stop() -> None:
        if not stop.done():
            stop.set_result(None)
    for s in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(s, request_stop)
        except NotImplementedError:
            return False
    return True


async def serve(cfg: Config) -> None:
    url = chrome_ws_url(cfg)
    print(f"connecting to Chrome at {url.split('/devtools')[0]} (waiting up to "
          f"{cfg.approve_timeout:.0f}s for Allow)", flush=True)
    try:
        up = await websockets.connect(url, open_timeout=cfg.approve_timeout,
                                      max_size=2**28, ping_interval=None)
    except TimeoutError as e:
        raise CdpError(f"Chrome did not accept the debugging connection within "
                       f"{cfg.approve_timeout:.0f}s (Allow was not clicked)") from e
    await up.send(json.dumps({"id": 0, "method": "Browser.getVersion"}))
    product = json.loads(await up.recv()).get("result", {}).get("product", "Chrome")
    relay = Relay(up, cfg.relay_port, secrets.token_urlsafe(24), product)
    async with websockets.serve(relay.handle, "127.0.0.1", cfg.relay_port,
                                process_request=relay.process_request,
                                max_size=2**28, ping_interval=None):
        loop = asyncio.get_running_loop()
        stop = loop.create_future()
        pump = asyncio.create_task(relay.pump_upstream())
        # Everything after the state file is written sits inside try/finally: a
        # failure must never leave a state file behind for a relay that is gone.
        try:
            RELAY_STATE.parent.mkdir(parents=True, exist_ok=True)
            RELAY_STATE.write_text(json.dumps(
                {"pid": os.getpid(), "port": cfg.relay_port, "token": relay.token}))
            os.chmod(RELAY_STATE, 0o600)
            install_stop_signals(loop, stop)
            print(f"relay up on 127.0.0.1:{cfg.relay_port} for {product}", flush=True)
            await asyncio.wait({pump, stop}, return_when=asyncio.FIRST_COMPLETED)
        except websockets.ConnectionClosed:
            pass
        finally:
            RELAY_STATE.unlink(missing_ok=True)
            pump.cancel()
            await up.close()
    print("relay stopped (Chrome closed the connection or stop requested)", flush=True)


def _stop() -> None:
    try:
        st = json.loads(RELAY_STATE.read_text())
    except (OSError, ValueError):
        print("no relay running")
        return
    # Kill only a relay that answers on its port with the token it wrote: a state
    # file left by a relay that died may name a pid another process now has.
    info = json_version("127.0.0.1", st.get("port", 0)) or {}
    if not str(info.get("webSocketDebuggerUrl", "")).endswith(f"/devtools/browser/{st.get('token')}"):
        RELAY_STATE.unlink(missing_ok=True)
        print("relay was not running; cleared stale state")
        return
    try:
        os.kill(st["pid"], signal.SIGTERM)
    except OSError:                      # ProcessLookupError on POSIX, WinError 87 on Windows
        RELAY_STATE.unlink(missing_ok=True)
        print("relay was not running; cleared stale state")
        return
    # On Windows os.kill(SIGTERM) is TerminateProcess: the relay gets no chance to
    # remove its own state file, so it is removed here (on POSIX the relay does it).
    RELAY_STATE.unlink(missing_ok=True)
    print(f"stopped relay (pid {st['pid']})")


def main() -> None:
    p = argparse.ArgumentParser(prog="playconsole.cdp_relay")
    p.add_argument("--stop", action="store_true", help="stop the running relay")
    p.add_argument("--env", default=".env")
    a = p.parse_args()
    if a.stop:
        _stop()
        return
    raw = os.environ.get("PLAY_RELAY_CFG")
    if raw:
        cfg = Config.model_validate_json(raw)
    else:
        from .config import load_config
        cfg = load_config(a.env)
    try:
        asyncio.run(serve(cfg))
    except (CdpError, OSError) as e:
        print(f"error: {e}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
