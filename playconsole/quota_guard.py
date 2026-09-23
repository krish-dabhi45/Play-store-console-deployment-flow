"""Local quota guard for createAppV2.

createAppV2 is rate-limited PER GOOGLE ACCOUNT, server-side: the block is HTTP 429
with google.rpc code 8 (RESOURCE_EXHAUSTED), keyed to the developer id, and it hits
the Play Console web UI and this tool identically. No client can raise that limit.
The only thing under our control is not SPENDING attempts while the account is
throttled — every attempt refreshes Google's window and lengthens the wait.

So this guard records each createAppV2 outcome locally and refuses IN PYTHON —
touching neither Chrome nor Google — while the one rule below is in force.

ONE RULE, a constant in this file, not a setting: a per-account server limit is
not something a local .env should be able to talk itself out of.

  429 LOCKOUT — one HTTP 429 from createAppV2 locks creates for 7 days from that
  429. Flat, not escalating: a 429 means the account's window is spent, and
  re-probing it early is what keeps it spent.

There is no local cap on how many apps a day this tool creates; successful
creates are still logged ("ok"), but no rule reads them. `--force` skips the
lockout. The guard NEVER contacts Google and NEVER changes account state — it only
decides whether attempting now is worthwhile.

State is a small JSON list in the git-ignored secrets/ dir (cfg.create_history_file
— the one thing that IS configurable, since it is just a path).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

DAY = 24 * 3600
WEEK = 7 * DAY

#: How long one HTTP 429 locks out further creates.
LOCKOUT_SECONDS = WEEK

# Outcomes we record:
#   "ok"  — createAppV2 returned an app id (a log of what this tool created; no
#           rule reads it)
#   "429" — createAppV2 was rate-limited (the window is spent): starts the lockout
# We deliberately do NOT record timeouts or other errors: on a timeout the app may
# or may not exist, so counting it either way would be a guess.
_KINDS = ("ok", "429")

# Keep at most this much history on disk; nothing older can affect the lockout.
_RETAIN_SECONDS = WEEK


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


def cooldown_remaining(events, now):
    """Pure: seconds to wait before the next create, and a human reason.

    A 429 locks creates for LOCKOUT_SECONDS from the LAST 429; successful creates
    never block. (0.0, "") means it is clear to attempt now."""
    blocks = [e["ts"] for e in events if e["kind"] == "429"]
    if not blocks:
        return 0.0, ""
    last = max(blocks)
    rem = LOCKOUT_SECONDS - (now - last)
    if rem <= 0:
        return 0.0, ""
    return rem, (f"createAppV2 returned HTTP 429 on {_at(last)}; this account "
                 f"is locked out for {_fmt(LOCKOUT_SECONDS)} from then")


def check(cfg, *, now: float | None = None):
    """Load history and decide. Returns (wait_seconds, reason); 0.0 → clear."""
    now = time.time() if now is None else now
    return cooldown_remaining(_load(_path(cfg)), now)


def _fmt(seconds: float) -> str:
    """A compact human duration: '45s', '12m 30s', '1h 05m', '6d 04h'."""
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    if s < DAY:
        return f"{s // 3600}h {(s % 3600) // 60:02d}m"
    return f"{s // DAY}d {(s % DAY) // 3600:02d}h"


def _at(ts: float) -> str:
    """A local timestamp for a reason line, e.g. 'Thu 18 Sep 14:37'."""
    return time.strftime("%a %d %b %H:%M", time.localtime(ts))


def clear_at(wait_seconds: float, *, now: float | None = None) -> str:
    """Local wall-clock time when a wait ends: 'at 14:37' today, else a full date."""
    now = time.time() if now is None else now
    end = now + wait_seconds
    if time.localtime(end).tm_yday == time.localtime(now).tm_yday:
        return time.strftime("%H:%M:%S", time.localtime(end))
    return _at(end)
