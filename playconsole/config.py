"""Central configuration, loaded from environment / .env (see envfile.py)."""
from __future__ import annotations

from pydantic import BaseModel, ValidationError, field_validator

import envfile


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
    approve_timeout: float = 60.0           # wait for you to click Allow on Chrome's prompt
    relay_port: int = 9223                  # local relay port (see cdp_relay.py)
    chrome_profile_dir: str = "secrets/chrome_profile"

    # --- create timing / language ---
    default_language: str = "en-US"         # PLAY_LANGUAGE; createAppV2 default store language
    create_timeout: float = 60.0            # createAppV2 + signing + integrity
    ready_timeout: float = 30.0             # after create, poll GET apps/<id>/setup until 200

    # --- createAppV2 quota guard. Only the log's PATH is configurable: the two
    # rules (5 creates/day, 7-day lockout after a 429) are constants in
    # quota_guard.py, because they model a limit Google enforces per account. ---
    create_history_file: str = "secrets/create_history.json"  # local outcome log

    # --- the app to create (so a filled .env needs no CLI args) ---
    app_name: str = ""                      # PLAY_APP_NAME; CLI arg overrides it
    package_name: str = ""                  # PLAY_APP_PACKAGE; --package overrides it.
                                            # Required.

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


_ENV = {
    "developer_id": "PLAY_DEVELOPER_ID",
    "cdp_host": "PLAY_CDP_HOST",
    "cdp_port": "PLAY_CDP_PORT",
    "approve_timeout": "PLAY_APPROVE_TIMEOUT",
    "relay_port": "PLAY_RELAY_PORT",
    "chrome_profile_dir": "PLAY_CHROME_PROFILE_DIR",
    "default_language": "PLAY_LANGUAGE",
    "create_timeout": "PLAY_CREATE_TIMEOUT",
    "ready_timeout": "PLAY_READY_TIMEOUT",
    "create_history_file": "PLAY_CREATE_HISTORY",
    "app_name": "PLAY_APP_NAME",
    "package_name": "PLAY_APP_PACKAGE",
    "service_account_json": "PLAY_SERVICE_ACCOUNT_JSON",
}


def load_config(env_path: str = ".env") -> Config:
    """Read .env, let real env vars override, validate.

    A bad or missing setting is raised as ConfigError (a clean operator message),
    never pydantic's raw ValidationError + stack trace.
    """
    data = envfile.collect(env_path, _ENV)
    # Keep developer_id even when unset, so its validator gives the real message
    # ("set PLAY_DEVELOPER_ID …") instead of pydantic's bare "field required".
    data.setdefault("developer_id", "")
    try:
        return Config(**data)
    except ValidationError as e:
        msg = e.errors()[0]["msg"].removeprefix("Value error, ")
        raise ConfigError(msg) from None
