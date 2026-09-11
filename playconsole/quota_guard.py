"""Local cooldown guard for createAppV2.

createAppV2 is rate-limited PER GOOGLE ACCOUNT, server-side: the block is HTTP 429
with google.rpc code 8 (RESOURCE_EXHAUSTED), keyed to the developer id, and it hits
the Play Console web UI and this tool identically. No client can raise that limit.
The only thing under our control is not SPENDING attempts while the account is
throttled — every attempt (and the signing/integrity retries in create_direct)
refreshes Google's throttle window and lengthens the wait.

So this guard records each createAppV2 outcome locally and, before the next create,
refuses IN PYTHON — touching neither Chrome nor Google — when we are inside a
cooldown window. That turns an eventual server 429 into a clean, immediate
"wait N seconds" instead of a wasted round trip that makes the throttle worse.

It is advisory, not a real limit:
  - state is a small JSON list in the git-ignored secrets/ dir;
  - every threshold is configurable (see Config / .env);
  - --force (or a cfg bypass) skips it entirely;
  - it NEVER contacts Google and NEVER changes account state — it only decides
    whether attempting is worthwhile right now.

Cooldown model (all in cooldown_remaining, which is pure and unit-tested):
  - after a 429, wait `quota_cooldown`, doubling per CONSECUTIVE trailing 429
    (base, 2*base, 4*base, …) capped at `quota_cooldown_max` — mirroring how
    repeated hits escalate Google's own window;
  - after a successful create, wait at least `create_min_interval` before the next
    one, to keep bursts from tripping the server limit in the first place.
The effective wait is the longer of the two.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

# Outcomes we record. Only these two are meaningful to the cooldown:
#   "ok"  — createAppV2 returned an app id (this CONSUMED account quota)
#   "429" — createAppV2 was rate-limited (the window is hot right now)
# We deliberately do NOT record timeouts or other errors: on a timeout the app may
# or may not exist, so inventing a cooldown from it would be a guess.
_KINDS = ("ok", "429")

# Keep at most this much history on disk; older events cannot affect any cooldown.
_RETAIN_SECONDS = 24 * 3600


def _path(cfg) -> Path:
    return Path(cfg.create_history_file).expanduser()


def _load(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    out = []
    for e in data:
        if isinstance(e, dict) and e.get("kind") in _KINDS:
            try:
                out.append({"ts": float(e["ts"]), "kind": e["kind"]})
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _save(path: Path, events: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(events))


def record(cfg, kind: str, *, now: float | None = None) -> None:
    """Append one createAppV2 outcome ('ok' or '429') to the local history."""
    if kind not in _KINDS:
        raise ValueError(f"kind must be one of {_KINDS}, got {kind!r}")
    now = time.time() if now is None else now
    path = _path(cfg)
    events = _load(path)
    events.append({"ts": now, "kind": kind})
    events = [e for e in events if now - e["ts"] <= _RETAIN_SECONDS]
    _save(path, events)


def cooldown_remaining(events, now, *, min_interval, base, cap):
    """Pure: seconds to wait before the next create, and a human reason.

    Returns (0.0, "") when it is clear to attempt now."""
    if not events:
        return 0.0, ""
    ev = sorted(events, key=lambda e: e["ts"])
    waits: list[tuple[float, str]] = []

    # 429 backoff: count the CONSECUTIVE trailing 429s (a success resets the run).
    trailing = 0
    for e in reversed(ev):
        if e["kind"] == "429":
            trailing += 1
        else:
            break
    if trailing:
        last = ev[-1]["ts"]
        cd = min(base * (2 ** (trailing - 1)), cap)
        rem = cd - (now - last)
        if rem > 0:
            waits.append((rem,
                          f"{trailing} recent quota block(s) (HTTP 429); "
                          f"backoff is {_fmt(cd)} after the last one"))

    # Min spacing between SUCCESSFUL creates.
    last_ok = next((e["ts"] for e in reversed(ev) if e["kind"] == "ok"), None)
    if last_ok is not None:
        rem = min_interval - (now - last_ok)
        if rem > 0:
            waits.append((rem,
                          f"last create was {_fmt(now - last_ok)} ago; "
                          f"minimum spacing is {_fmt(min_interval)}"))

    if not waits:
        return 0.0, ""
    return max(waits, key=lambda w: w[0])


def check(cfg, *, now: float | None = None):
    """Load history and decide. Returns (wait_seconds, reason); 0.0 → clear."""
    now = time.time() if now is None else now
    return cooldown_remaining(
        _load(_path(cfg)), now,
        min_interval=cfg.create_min_interval,
        base=cfg.quota_cooldown,
        cap=cfg.quota_cooldown_max)


def _fmt(seconds: float) -> str:
    """A compact human duration: '45s', '12m 30s', '1h 05m'."""
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


def clear_at(wait_seconds: float, *, now: float | None = None) -> str:
    """Local wall-clock time when a wait ends, e.g. '14:37:09'."""
    now = time.time() if now is None else now
    return time.strftime("%H:%M:%S", time.localtime(now + wait_seconds))
