"""The CDP relay on Windows: it must survive past Chrome's "Allow" and outlive the
run that started it, or every run asks "Allow remote debugging?" again.

Reported 2026-09-24 from Windows (Python 3.14): the relay connected, then died in
loop.add_signal_handler -> NotImplementedError (asyncio has no signal handlers on
Windows), taking the approved Chrome connection with it."""
import asyncio
import json
import socket

import pytest

from playconsole import cdp, cdp_relay
from playconsole.config import Config


class FakeChrome:
    """Chrome's browser WebSocket: answers Browser.getVersion, then stays open until
    closed (Chrome dropping the connection)."""
    def __init__(self):
        self._closed = asyncio.Event()

    async def send(self, msg):
        pass

    async def recv(self):
        return json.dumps({"id": 0, "result": {"product": "Chrome/153.0"}})

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self._closed.wait()
        raise StopAsyncIteration

    async def close(self):
        self._closed.set()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _windows_loop(self, *args, **kwargs):
    raise NotImplementedError          # what asyncio's Windows event loops do


def test_relay_stays_up_on_a_loop_without_signal_handlers(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    port, chrome = _free_port(), FakeChrome()
    cfg = Config(developer_id="1", relay_port=port)

    async def fake_connect(url, **kwargs):
        return chrome

    monkeypatch.setattr(cdp_relay, "chrome_ws_url", lambda cfg: "ws://127.0.0.1:1/devtools/browser/x")
    monkeypatch.setattr(cdp_relay.websockets, "connect", fake_connect)

    async def scenario():
        monkeypatch.setattr(type(asyncio.get_running_loop()), "add_signal_handler", _windows_loop)
        task = asyncio.create_task(cdp_relay.serve(cfg))
        info = None
        for _ in range(100):
            await asyncio.sleep(0.05)
            if task.done():
                break
            info = await asyncio.to_thread(cdp.json_version, "127.0.0.1", port)
            if info:
                break
        up_after_allow = not task.done()
        await chrome.close()                          # Chrome drops the connection
        await asyncio.wait_for(task, 5)               # raises here if serve() crashed
        return up_after_allow, info

    up_after_allow, info = asyncio.run(scenario())
    assert up_after_allow, "the relay died after connecting to Chrome"
    assert info["webSocketDebuggerUrl"].startswith(f"ws://127.0.0.1:{port}/devtools/browser/")
    assert not (tmp_path / "secrets" / "cdp_relay.json").exists()   # cleaned up on the way out


def test_signal_handlers_installed_where_asyncio_has_them():
    calls = []
    posix = type("Loop", (), {"add_signal_handler": lambda self, s, cb: calls.append(s)})()
    windows = type("Loop", (), {"add_signal_handler": _windows_loop})()
    assert cdp_relay.install_stop_signals(posix, asyncio.Future(loop=asyncio.new_event_loop())) is True
    assert len(calls) == 2
    assert cdp_relay.install_stop_signals(windows, None) is False


@pytest.mark.parametrize("os_name,expected", [
    ("nt", {"creationflags": 0x00000008 | 0x00000200}),   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    ("posix", {"start_new_session": True}),
])
def test_relay_is_started_detached_from_the_run(os_name, expected):
    """Windows ignores start_new_session: Ctrl+C in the starting terminal, or closing
    it, would end the relay and the next run would ask for Allow again."""
    assert cdp.detached_popen_kwargs(os_name) == expected


# ------------------------------------------------------------------------ --stop

@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "secrets" / "cdp_relay.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"pid": 4242, "port": 9223, "token": "tok"}))
    kills = []
    monkeypatch.setattr(cdp_relay.os, "kill", lambda pid, sig: kills.append(pid))
    return path, kills


def test_stop_kills_only_a_relay_that_answers_with_its_token(state, monkeypatch, capsys):
    path, kills = state
    monkeypatch.setattr(cdp_relay, "json_version", lambda host, port: {
        "webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/browser/tok"})
    cdp_relay._stop()
    assert kills == [4242] and not path.exists()
    assert "stopped relay (pid 4242)" in capsys.readouterr().out


@pytest.mark.parametrize("answer", [None, {"webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/browser/other"}])
def test_stale_state_never_kills_the_pid_it_names(state, monkeypatch, capsys, answer):
    """A relay that died leaves its pid in the file; that pid may now be another process."""
    path, kills = state
    monkeypatch.setattr(cdp_relay, "json_version", lambda host, port: answer)
    cdp_relay._stop()
    assert kills == [] and not path.exists()
    assert "cleared stale state" in capsys.readouterr().out


def test_stop_handles_the_windows_error_for_a_dead_pid(state, monkeypatch, capsys):
    path, _ = state
    monkeypatch.setattr(cdp_relay, "json_version", lambda host, port: {
        "webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/browser/tok"})

    def winerror_87(pid, sig):
        raise OSError(22, "The parameter is incorrect")   # os.kill on Windows, pid gone

    monkeypatch.setattr(cdp_relay.os, "kill", winerror_87)
    cdp_relay._stop()
    assert not path.exists() and "cleared stale state" in capsys.readouterr().out
