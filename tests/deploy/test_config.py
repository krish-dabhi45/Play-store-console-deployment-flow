"""A .env created from the template (play_pipeline/env.example — what `play-pipeline
setup` and the dashboard's Settings write) must give a config that loads.

python-dotenv reads `KEY=   # note` as the literal value '# note', so no key with
an empty value may carry an inline comment: `LLM_MAX_TOKENS=  # ...` made every
`python -m deploy` command fail with an int_parsing error. This pins the file
itself, not a hand-written fixture, so a future edit that reintroduces the shape
fails here instead of at the operator's first run.
"""
import re
import shutil
from pathlib import Path

import pytest

from deploy.config import _ENV, load_config

ROOT = Path(__file__).parents[2]
ENV_EXAMPLE = ROOT / "play_pipeline" / "env.example"


def test_env_example_loads(tmp_path, monkeypatch):
    for key in _ENV.values():
        monkeypatch.delenv(key, raising=False)
    shutil.copy(ENV_EXAMPLE, tmp_path / ".env")
    cfg = load_config(str(tmp_path / ".env"))
    assert cfg.llm_max_tokens == 8192
    assert (cfg.llm_retry_backoff_seconds, cfg.llm_retry_backoff_cap_seconds) == (2.0, 30.0)


def test_no_empty_key_carries_an_inline_comment():
    """The shape that broke it: `KEY=` followed by an inline `#` comment."""
    offenders = [line for line in ENV_EXAMPLE.read_text().splitlines()
                 if re.match(r"^\s*[A-Z_][A-Z0-9_]*=\s+#", line)]
    assert offenders == [], f"inline comment on an empty value: {offenders}"


def test_every_config_field_is_reachable_from_the_environment():
    """A field with no _ENV entry can never be set by an operator."""
    from deploy.config import DeployConfig
    assert set(DeployConfig.model_fields) - set(_ENV) == set()


# ------------------------------------------------------------------ malformed .env

def _env(tmp_path, body: str) -> str:
    p = tmp_path / ".env"
    p.write_text(body)
    return str(p)


def test_a_bad_value_names_its_environment_variable(tmp_path, monkeypatch):
    """The operator edits LLM_MAX_ATTEMPTS, not llm_max_attempts, so that is the
    name the error has to carry."""
    from deploy.config import ConfigError
    for key in _ENV.values():
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ConfigError) as e:
        load_config(_env(tmp_path, "LLM_MAX_ATTEMPTS=not-a-number\n"))
    assert e.value.problems == [
        ("LLM_MAX_ATTEMPTS", "Input should be a valid integer, unable to parse string as an integer")]


def test_every_bad_value_is_reported_not_just_the_first(tmp_path, monkeypatch):
    from deploy.config import ConfigError
    for key in _ENV.values():
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ConfigError) as e:
        load_config(_env(tmp_path, "LLM_MAX_ATTEMPTS=x\nPLAY_MAX_RETRIES=y\nPLAY_TARGET_TRACK=prod\n"))
    assert {var for var, _ in e.value.problems} == {
        "LLM_MAX_ATTEMPTS", "PLAY_MAX_RETRIES", "PLAY_TARGET_TRACK"}


@pytest.mark.parametrize("command", [
    ["manufacture", "--input", "examples/relay-habit-tracker.play.json"],
    ["plan", "--spec", "spec.json"],
    ["deploy", "--spec", "spec.json"],
    ["status", "--run-id", "x"],
])
def test_every_command_reports_a_bad_env_instead_of_a_traceback(command, tmp_path, monkeypatch, capsys):
    import deploy.cli as cli
    for key in _ENV.values():
        monkeypatch.delenv(key, raising=False)
    env = _env(tmp_path, "PLAY_TARGET_TRACK=prod\n")
    assert cli.main(["--env", env] + command) == 2
    assert "CONFIG BLOCKED PLAY_TARGET_TRACK: " in capsys.readouterr().err
