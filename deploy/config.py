"""Deploy pipeline configuration, loaded from environment / .env.

Reads .env the same way playconsole does — both go through envfile.collect().

What to deploy — package, track, build, rollout, content — lives in the input
file, its only source. This holds credentials, runtime knobs, and one optional
SAFETY PIN: PLAY_TARGET_TRACK, which refuses a spec aimed at another track. There
is deliberately no package pin; app.package_name in the input file is the single
answer, so there is never a second one to disagree with it.
"""
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ValidationError as PydanticError, field_validator

import envfile

_TRACKS = {"internal", "alpha", "beta", "production"}
# The folder the tool is run from is its workspace (.env, secrets/, the run database
# and this output dir all live there), so an installed copy writes next to the user's
# .env, never into site-packages.
OUTPUT_DIR = Path.cwd() / "output"


class ConfigError(Exception):
    """The .env / environment is malformed. Reports the ENV VAR the operator
    actually edits, not the python field name behind it."""

    def __init__(self, problems: list[tuple[str, str]]):
        self.problems = problems
        super().__init__("; ".join(f"{var}: {msg}" for var, msg in problems))


class DeployConfig(BaseModel):
    service_account_json: str = ""          # required for plan/deploy, not manufacture
    target_track: str | None = None         # safety pin
    db_path: str = "deploy_runs.db"
    max_retries: int = 5
    backoff_cap_s: float = 60.0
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
    llm_retry_backoff_seconds: float = 2.0
    llm_retry_backoff_cap_seconds: float = 30.0

    @field_validator("target_track")
    @classmethod
    def _valid_track(cls, v: str | None) -> str | None:
        if v is not None and v not in _TRACKS:
            raise ValueError(f"PLAY_TARGET_TRACK must be one of {sorted(_TRACKS)}, got {v!r}")
        return v


_ENV = {
    "service_account_json": "PLAY_SERVICE_ACCOUNT_JSON",
    "target_track": "PLAY_TARGET_TRACK",
    "db_path": "PLAY_DB_PATH",
    "max_retries": "PLAY_MAX_RETRIES",
    "backoff_cap_s": "PLAY_BACKOFF_CAP",
    "require_approval": "PLAY_REQUIRE_APPROVAL",
    "nvidia_api_key": "NVIDIA_API_KEY",
    "nvidia_base_url": "NVIDIA_BASE_URL",
    "nvidia_model": "NVIDIA_MODEL",
    "nvidia_rpm": "NVIDIA_RPM",
    "llm_temperature_content": "LLM_TEMPERATURE_CONTENT",
    "llm_max_attempts": "LLM_MAX_ATTEMPTS",
    "llm_request_timeout": "LLM_REQUEST_TIMEOUT",
    "llm_max_tokens": "LLM_MAX_TOKENS",
    "llm_retry_backoff_seconds": "LLM_RETRY_BACKOFF_SECONDS",
    "llm_retry_backoff_cap_seconds": "LLM_RETRY_BACKOFF_CAP_SECONDS",
}


def load_config(env_path: str = ".env") -> DeployConfig:
    """Read .env, let real env vars override, validate.

    A bad value is a ConfigError naming its environment variable, not a pydantic
    traceback: a typo in .env otherwise breaks every command with a stack trace
    that never mentions the line to fix."""
    return config_from(envfile.collect(env_path, _ENV))


def config_from(raw: dict[str, str]) -> DeployConfig:
    """Validate {field: raw string} (as envfile.collect returns it). Split out of
    load_config so the Settings page checks proposed values with this exact code,
    without the process environment overriding them."""
    raw = dict(raw)
    if "require_approval" in raw:
        raw["require_approval"] = str(raw["require_approval"]).strip().lower() in {"1", "true", "yes", "on"}
    try:
        return DeployConfig(**raw)
    except PydanticError as e:
        raise ConfigError([
            (_ENV.get(str(err["loc"][0]), str(err["loc"][0])) if err["loc"] else "config",
             err["msg"].removeprefix("Value error, "))
            for err in e.errors()]) from None
