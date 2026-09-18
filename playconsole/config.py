"""Central configuration, loaded from environment / .env.

The .env FILE is read into a local mapping (dotenv_values — never mutates
os.environ), and a real environment variable overrides the file.
"""
from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, ValidationError, field_validator

try:
    from dotenv import dotenv_values
except ImportError:  # pragma: no cover
    dotenv_values = None


class ConfigError(RuntimeError):
    """A bad or missing setting, phrased for the operator — raised instead of
    leaking pydantic's raw ValidationError (which names the internal field, not
    the env var, and prints a stack trace the user cannot act on)."""


class Config(BaseModel):
    # --- identity ---
    developer_id: str                       # the numeric id in the console URL:
                                            # play.google.com/console/u/0/developers/<THIS>/…

    # --- Chrome connection, through the local relay (cdp_relay.py) that holds the
    # one approved debug connection so "Allow remote debugging?" is asked once ---
    cdp_host: str = "127.0.0.1"
    cdp_port: int | None = None             # a debug port to attach to; else auto-discovered
    cdp_autolaunch: bool = True             # if no debug Chrome is found, launch a dedicated one
    launch_timeout: float = 30.0            # wait for an auto-launched CDP port
    approve_timeout: float = 60.0           # wait for you to click Allow on Chrome's prompt
    relay_port: int = 9223                  # local relay port (see cdp_relay.py)
    chrome_profile_dir: str = "secrets/chrome_profile"

    # --- create timing / language ---
    default_language: str = "en-US"         # PLAY_LANGUAGE; createAppV2 default store language
    element_timeout: float = 15.0           # per-element wait (--form)
    create_timeout: float = 60.0            # createAppV2 + signing + integrity
    ready_timeout: float = 30.0             # after create, poll GET apps/<id>/setup until 200
    screenshot_dir: str = "screenshots"     # failure screenshots land here (--form)

    # --- createAppV2 cooldown guard (advisory; Google's real per-account 429 limit
    # is server-side — see quota_guard.py). Used by quota_guard.check(cfg). ---
    create_history_file: str = "secrets/create_history.json"  # local outcome log
    create_min_interval: float = 60.0       # min seconds between successful creates
    quota_cooldown: float = 900.0           # base wait after a 429; doubles per consecutive 429
    quota_cooldown_max: float = 3600.0      # cap on the escalating backoff

    # --- the app to create (so a filled .env needs no CLI args) ---
    app_name: str = ""                      # PLAY_APP_NAME; CLI arg overrides it
    package_name: str = ""                  # PLAY_APP_PACKAGE; --package overrides it.
                                            # Required by the direct create path.
    is_game: bool = False                   # PLAY_APP_GAME (default: app)
    is_free: bool = True                    # PLAY_APP_FREE (default: free)

    # --- handoff (read by YOUR androidpublisher REST automation, not by create) ---
    service_account_json: str = ""

    @field_validator("developer_id")
    @classmethod
    def _numeric(cls, v: str) -> str:
        if not v or not str(v).isdigit():
            raise ValueError(
                "PLAY_DEVELOPER_ID must be the numeric id from your console URL "
                "(play.google.com/console/u/0/developers/<id>/…)")
        return str(v)


def _as_bool(v: str | None, default: bool) -> bool:
    if v is None:
        return default
    return str(v).strip().lower() in {"1", "true", "yes", "on"}


def load_config(env_path: str = ".env") -> Config:
    """Read .env into a local mapping, let real env vars override, validate.

    A bad or missing setting is raised as ConfigError (a clean operator message),
    never pydantic's raw ValidationError + stack trace.
    """
    file_map: dict[str, str] = {}
    if dotenv_values and Path(env_path).is_file():
        file_map = {k: v for k, v in dotenv_values(env_path).items() if v is not None}

    def pick(key: str) -> str | None:
        return os.environ.get(key, file_map.get(key))

    raw = {
        "developer_id": pick("PLAY_DEVELOPER_ID"),
        "cdp_host": pick("PLAY_CDP_HOST"),
        "cdp_port": pick("PLAY_CDP_PORT"),
        "approve_timeout": pick("PLAY_APPROVE_TIMEOUT"),
        "relay_port": pick("PLAY_RELAY_PORT"),
        "chrome_profile_dir": pick("PLAY_CHROME_PROFILE_DIR"),
        "default_language": pick("PLAY_LANGUAGE"),
        "element_timeout": pick("PLAY_ELEMENT_TIMEOUT"),
        "create_timeout": pick("PLAY_CREATE_TIMEOUT"),
        "ready_timeout": pick("PLAY_READY_TIMEOUT"),
        "screenshot_dir": pick("PLAY_SCREENSHOT_DIR"),
        "create_history_file": pick("PLAY_CREATE_HISTORY"),
        "create_min_interval": pick("PLAY_CREATE_MIN_INTERVAL"),
        "quota_cooldown": pick("PLAY_QUOTA_COOLDOWN"),
        "quota_cooldown_max": pick("PLAY_QUOTA_COOLDOWN_MAX"),
        "app_name": pick("PLAY_APP_NAME"),
        "package_name": pick("PLAY_APP_PACKAGE"),
        "is_game": _as_bool(pick("PLAY_APP_GAME"), False),
        "is_free": _as_bool(pick("PLAY_APP_FREE"), True),
        "service_account_json": pick("PLAY_SERVICE_ACCOUNT_JSON"),
    }
    data = {k: v for k, v in raw.items() if v is not None}
    # Keep developer_id even when unset, so its validator gives the real message
    # ("set PLAY_DEVELOPER_ID …") instead of pydantic's bare "field required".
    data.setdefault("developer_id", "")
    try:
        return Config(**data)
    except ValidationError as e:
        msg = e.errors()[0]["msg"].removeprefix("Value error, ")
        raise ConfigError(msg) from None
