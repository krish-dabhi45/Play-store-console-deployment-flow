"""Central configuration, loaded from environment / .env.

Mirrors the ASC pipeline's config discipline: no secret hardcoded, the .env FILE
is read into a local mapping (dotenv_values — never mutates os.environ), and a
real environment variable overrides the file. Nothing here writes to os.environ.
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
    """A bad or missing setting, phrased for the operator. Raised instead of
    leaking pydantic's raw ValidationError, which names the internal field, not
    the env var, and prints a stack trace the user cannot act on."""


class Config(BaseModel):
    # --- identity ---
    developer_id: str                       # the 19-digit id in the console URL:
                                            # play.google.com/console/u/0/developers/<THIS>/…

    # --- attach to a Chrome that is ALREADY exposing a CDP debug port ---
    # This tool NEVER launches a browser. It looks for a debug port; if there is
    # none it stops with a message. Set PLAY_CDP_PORT to the port your Chrome was
    # started on with --remote-debugging-port; the port is also auto-discovered
    # from Chrome's DevToolsActivePort file (chrome_profile_dir + default Chrome).
    cdp_host: str = "127.0.0.1"
    cdp_port: int | None = None
    # If nothing is listening on cdp_port: OFF (default) → fail with clear
    # instructions, never surprise-spawn a window. ON → auto-launch a dedicated
    # debug Chrome on chrome_profile_dir and attach (opt in explicitly).
    cdp_autolaunch: bool = False
    launch_timeout: float = 30.0            # wait for an auto-launched CDP port
    approve_timeout: float = 60.0           # wait for you to click Allow on Chrome's
                                            # "Allow remote debugging?" prompt
    relay_port: int = 9223                  # local relay holding the ONE approved
                                            # Chrome connection (see cdp_relay.py)

    # --- launch mode (used only when cdp_port is unset) ---
    chrome_profile_dir: str = "secrets/chrome_profile"  # dedicated, logged-in profile
    headless: bool = True                   # no visible window; the engine still runs
    default_language: str = "en-US"         # applied as the Chrome locale; the create
                                            # form's "Default language" pre-selects it
    element_timeout: float = 15.0           # per-element wait
    create_timeout: float = 60.0            # wait for the URL to reach /app/<id>/
    screenshot_dir: str = "screenshots"     # failure screenshots land here

    # --- local createAppV2 cooldown guard (advisory; Google enforces the real,
    # per-account server-side limit — see quota_guard.py) ---
    create_history_file: str = "secrets/create_history.json"  # local outcome log
    create_min_interval: float = 60.0       # min seconds between successful creates
    quota_cooldown: float = 900.0           # base wait after one 429; doubles per
                                            # consecutive 429, capped below
    quota_cooldown_max: float = 3600.0      # cap on the escalating 429 backoff

    # --- the app to create (so a filled .env needs no CLI args) ---
    app_name: str = ""                      # PLAY_APP_NAME; CLI arg overrides it
    is_game: bool = False                   # PLAY_APP_GAME (default: app)
    is_free: bool = True                    # PLAY_APP_FREE (default: free)

    # --- handoff (used by YOUR androidpublisher REST automation, not by create) ---
    service_account_json: str = ""          # path to the service-account key; the
                                            # create step does not touch it — see README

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
    """Read .env into a local mapping, let real env vars override, validate."""
    file_map: dict[str, str] = {}
    if dotenv_values and Path(env_path).is_file():
        file_map = {k: v for k, v in dotenv_values(env_path).items() if v is not None}

    def pick(key: str) -> str | None:
        return os.environ.get(key, file_map.get(key))

    raw = {
        "developer_id": pick("PLAY_DEVELOPER_ID"),
        "cdp_host": pick("PLAY_CDP_HOST"),
        "cdp_port": pick("PLAY_CDP_PORT"),
        "cdp_autolaunch": _as_bool(pick("PLAY_CDP_AUTOLAUNCH"), True),
        "launch_timeout": pick("PLAY_LAUNCH_TIMEOUT"),
        "approve_timeout": pick("PLAY_APPROVE_TIMEOUT"),
        "relay_port": pick("PLAY_RELAY_PORT"),
        "chrome_profile_dir": pick("PLAY_CHROME_PROFILE_DIR"),
        "default_language": pick("PLAY_LANGUAGE"),
        "element_timeout": pick("PLAY_ELEMENT_TIMEOUT"),
        "create_timeout": pick("PLAY_CREATE_TIMEOUT"),
        "screenshot_dir": pick("PLAY_SCREENSHOT_DIR"),
        "create_history_file": pick("PLAY_CREATE_HISTORY"),
        "create_min_interval": pick("PLAY_CREATE_MIN_INTERVAL"),
        "quota_cooldown": pick("PLAY_QUOTA_COOLDOWN"),
        "quota_cooldown_max": pick("PLAY_QUOTA_COOLDOWN_MAX"),
        "app_name": pick("PLAY_APP_NAME"),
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
        err = e.errors()[0]
        msg = err["msg"].removeprefix("Value error, ")
        raise ConfigError(msg) from None