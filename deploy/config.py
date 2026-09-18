"""Deploy pipeline configuration, loaded from environment / .env.

Mirrors playconsole/config.py: the .env FILE is read into a local mapping
(dotenv_values — never mutates os.environ) and a real env var overrides it.

What to deploy (package, track, build, rollout, content) lives in the input
file. This holds only credentials, runtime knobs, and two optional SAFETY PINS:
if PLAY_PACKAGE_NAME / PLAY_TARGET_TRACK are set, a spec aimed elsewhere halts.
"""
from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, field_validator

try:
    from dotenv import dotenv_values
except ImportError:  # pragma: no cover
    dotenv_values = None

_TRACKS = {"internal", "alpha", "beta", "production"}


class DeployConfig(BaseModel):
    service_account_json: str = ""          # required for plan/deploy, not manufacture
    package_name: str | None = None         # safety pin
    target_track: str | None = None         # safety pin
    db_path: str = "deploy_runs.db"
    max_retries: int = 5
    backoff_cap_s: float = 60.0
    repair_attempts: int = 0
    require_approval: bool = True

    # LLM (manufacture only) — deploy/llm.py
    nvidia_api_key: str = ""
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_model: str = ""
    nvidia_rpm: int = 40                     # NVIDIA hosted endpoint cap (requests/minute)
    llm_temperature_content: float = 0.7
    llm_max_attempts: int = 3
    llm_request_timeout: float = 180.0      # <= 0 disables read timeout (reasoning models)
    llm_max_tokens: int | None = None       # output-token cap; unset = the model's own
                                            # default, which can truncate a full listing

    @field_validator("target_track")
    @classmethod
    def _valid_track(cls, v: str | None) -> str | None:
        if v is not None and v not in _TRACKS:
            raise ValueError(f"PLAY_TARGET_TRACK must be one of {sorted(_TRACKS)}, got {v!r}")
        return v


_ENV = {
    "service_account_json": "PLAY_SERVICE_ACCOUNT_JSON",
    "package_name": "PLAY_PACKAGE_NAME",
    "target_track": "PLAY_TARGET_TRACK",
    "db_path": "PLAY_DB_PATH",
    "max_retries": "PLAY_MAX_RETRIES",
    "backoff_cap_s": "PLAY_BACKOFF_CAP",
    "repair_attempts": "PLAY_REPAIR_ATTEMPTS",
    "require_approval": "PLAY_REQUIRE_APPROVAL",
    "nvidia_api_key": "NVIDIA_API_KEY",
    "nvidia_base_url": "NVIDIA_BASE_URL",
    "nvidia_model": "NVIDIA_MODEL",
    "nvidia_rpm": "NVIDIA_RPM",
    "llm_temperature_content": "LLM_TEMPERATURE_CONTENT",
    "llm_max_attempts": "LLM_MAX_ATTEMPTS",
    "llm_request_timeout": "LLM_REQUEST_TIMEOUT",
    "llm_max_tokens": "LLM_MAX_TOKENS",
}


def load_config(env_path: str = ".env") -> DeployConfig:
    """Read .env into a local mapping, let real env vars override, validate."""
    file_map: dict[str, str] = {}
    if dotenv_values and Path(env_path).is_file():
        file_map = {k: v for k, v in dotenv_values(env_path).items() if v}

    raw = {field: os.environ.get(env, file_map.get(env)) for field, env in _ENV.items()}
    raw = {k: v for k, v in raw.items() if v not in (None, "")}
    if "require_approval" in raw:
        raw["require_approval"] = str(raw["require_approval"]).strip().lower() in {"1", "true", "yes", "on"}
    return DeployConfig(**raw)
