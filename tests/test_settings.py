"""play_pipeline.settings — the .env behind `play-pipeline setup` and the dashboard's
Settings card: the template is complete, writes round-trip through python-dotenv
(the reader every command uses), and invalid values never reach the file."""
import json
import os
import stat

import pytest
from dotenv import dotenv_values

from deploy.config import _ENV as DEPLOY_ENV
from play_pipeline import settings, setup_wizard
from playconsole.config import _ENV as CONSOLE_ENV


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in settings.keys():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("PLAY_ENV", raising=False)


def sa_key_text(**over) -> str:
    """A key the pipeline's loader accepts: a real (throwaway) RSA key, so the check
    that parses it — google-auth, via load_credentials — runs for real."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    info = {"type": "service_account", "project_id": "p", "private_key_id": "0" * 40,
            "private_key": pem, "client_email": "deploy@p.iam.gserviceaccount.com",
            "client_id": "1", "token_uri": "https://oauth2.googleapis.com/token", **over}
    return json.dumps({k: v for k, v in info.items() if v is not None})


def _sa_key(tmp_path, **over):
    p = tmp_path / "sa.json"
    p.write_text(sa_key_text(**over))
    return str(p)


# --------------------------------------------------------------------- template

def test_template_lists_exactly_the_keys_the_code_reads():
    """Both directions: a key the code reads but the template lacks cannot be set
    from setup/Settings; a key the template has but no code reads is a setting that
    does nothing (PLAY_CDP_AUTOLAUNCH was one)."""
    assert set(settings.keys()) == set(DEPLOY_ENV.values()) | set(CONSOLE_ENV.values())


def test_every_setting_is_documented_and_required_keys_exist():
    undocumented = [s.key for s in settings.template() if not s.doc]
    assert undocumented == []
    assert set(settings.REQUIRED) <= set(settings.keys())
    assert settings.SECRET <= set(settings.keys())


def test_commented_template_examples_are_unset_not_defaults():
    """`# PLAY_CDP_PORT=9222` documents an example; a new .env must leave it unset
    (auto-discovery), not pin 9222."""
    start = settings.current(settings.TEMPLATE)
    assert start["PLAY_CDP_PORT"] == "" and start["PLAY_TARGET_TRACK"] == ""
    assert {s.key: s.default for s in settings.template()}["PLAY_CDP_PORT"] == "9222"


# --------------------------------------------------------------------- writing

@pytest.mark.parametrize("value", [
    "My App #1", "nvapi-a$b'c\"d\\e", "  spaced  ".strip(), "z-ai/glm-5.3-flash",
    "path with spaces/key.json", "it's", 'say "hi"', "C:\\keys\\sa.json", "a\\\\b", "tab\\t-not-a-tab",
])
def test_write_round_trips_through_dotenv(tmp_path, value):
    env = tmp_path / ".env"
    settings.write({"PLAY_APP_NAME": value}, env)
    assert dotenv_values(env)["PLAY_APP_NAME"] == value


def test_write_creates_from_template_and_keeps_every_other_line(tmp_path):
    env = tmp_path / ".env"
    settings.write({"PLAY_DEVELOPER_ID": "123"}, env)
    template = settings.TEMPLATE.read_text().splitlines()
    written = env.read_text().splitlines()
    assert len(written) == len(template)
    changed = [(a, b) for a, b in zip(template, written) if a != b]
    assert changed == [("PLAY_DEVELOPER_ID=", "PLAY_DEVELOPER_ID=123")]


def test_commented_example_is_uncommented_where_it_stands(tmp_path):
    env = tmp_path / ".env"
    settings.write({"PLAY_CDP_PORT": "9333"}, env)
    lines = env.read_text().splitlines()
    at = settings.TEMPLATE.read_text().splitlines().index("# PLAY_CDP_PORT=9222")
    assert lines[at] == "PLAY_CDP_PORT=9333"
    assert dotenv_values(env)["PLAY_CDP_PORT"] == "9333"


def test_inline_comment_is_kept_on_a_value_and_dropped_when_emptied(tmp_path):
    env = tmp_path / ".env"
    settings.write({"PLAY_CREATE_TIMEOUT": "90"}, env)
    assert "PLAY_CREATE_TIMEOUT=90   # createAppV2 + signing + integrity" in env.read_text().splitlines()
    assert dotenv_values(env)["PLAY_CREATE_TIMEOUT"] == "90"
    settings.write({"PLAY_CREATE_TIMEOUT": ""}, env)
    # `KEY=   # note` would read back as the value "# note" (tests/deploy/test_config.py)
    assert "PLAY_CREATE_TIMEOUT=" in env.read_text().splitlines()
    assert settings.current(env)["PLAY_CREATE_TIMEOUT"] == ""


def test_existing_file_keeps_unknown_lines_and_updates_every_copy(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# mine\nCUSTOM_THING=1\nNVIDIA_MODEL=old\nNVIDIA_MODEL=older\n")
    settings.write({"NVIDIA_MODEL": "new", "PLAY_DEVELOPER_ID": "42"}, env)
    assert env.read_text().splitlines() == [
        "# mine", "CUSTOM_THING=1", "NVIDIA_MODEL=new", "NVIDIA_MODEL=new", "PLAY_DEVELOPER_ID=42"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_written_env_is_owner_only(tmp_path):
    env = tmp_path / ".env"
    settings.write({"NVIDIA_API_KEY": "nvapi-secret"}, env)
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


# --------------------------------------------------------------------- checking

@pytest.mark.parametrize("key,value", [
    ("PLAY_MAX_RETRIES", "five"),            # deploy config
    ("PLAY_TARGET_TRACK", "staging"),        # deploy validator
    ("PLAY_DEVELOPER_ID", "abc"),            # playconsole validator
    ("PLAY_CDP_PORT", "x"),                  # playconsole int field
    ("NVIDIA_MODEL", "a\nb"),
])
def test_check_blocks_values_the_tool_refuses_naming_the_key(key, value):
    errors, _ = settings.check({**settings.current(settings.TEMPLATE), key: value})
    assert [k for k, _ in errors] == [key]


def test_check_blocks_dollar_brace_which_dotenv_would_expand(tmp_path):
    env = tmp_path / ".env"
    res = settings.apply({"NVIDIA_MODEL": "x${HOME}"}, env)
    assert res["ok"] is False and res["errors"][0]["key"] == "NVIDIA_MODEL" and not env.exists()


def test_check_warns_but_does_not_block_missing_setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                  # paths resolve against the workspace
    vals = settings.current(settings.TEMPLATE)
    errors, warnings = settings.check(vals)
    assert errors == []
    keys = [k for k, _ in warnings]
    assert set(settings.REQUIRED) - {"PLAY_SERVICE_ACCOUNT_JSON"} <= set(keys)
    # the template's default key path has no file behind it in a fresh folder
    assert "PLAY_SERVICE_ACCOUNT_JSON" in keys


def test_check_service_account_key(tmp_path):
    base = settings.current(settings.TEMPLATE)
    good = settings.check({**base, "PLAY_SERVICE_ACCOUNT_JSON": _sa_key(tmp_path)})[1]
    assert "PLAY_SERVICE_ACCOUNT_JSON" not in [k for k, _ in good]
    wrong = settings.check({**base, "PLAY_SERVICE_ACCOUNT_JSON": _sa_key(tmp_path, private_key=None)})[1]
    assert any(k == "PLAY_SERVICE_ACCOUNT_JSON" and "not a valid service-account key" in m for k, m in wrong)


# --------------------------------------------------------------------- apply / snapshot

def test_apply_writes_nothing_when_any_value_is_invalid(tmp_path):
    env = tmp_path / ".env"
    res = settings.apply({"PLAY_DEVELOPER_ID": "123", "PLAY_MAX_RETRIES": "x"}, env)
    assert res["ok"] is False and [e["key"] for e in res["errors"]] == ["PLAY_MAX_RETRIES"]
    assert not env.exists()


def test_apply_refuses_unknown_keys(tmp_path):
    res = settings.apply({"PYTHONPATH": "/evil"}, tmp_path / ".env")
    assert res["ok"] is False and res["errors"][0]["key"] == "PYTHONPATH"


def test_apply_creates_the_file_and_a_blank_secret_keeps_the_saved_one(tmp_path):
    env = tmp_path / ".env"
    first = settings.apply({"NVIDIA_API_KEY": "nvapi-first", "PLAY_DEVELOPER_ID": "123"}, env)
    assert first["ok"] and sorted(first["changed"]) == ["NVIDIA_API_KEY", "PLAY_DEVELOPER_ID"]
    second = settings.apply({"NVIDIA_API_KEY": "", "NVIDIA_MODEL": "z-ai/glm-5.3-flash"}, env)
    assert second["ok"] and second["changed"] == ["NVIDIA_MODEL"]
    assert dotenv_values(env)["NVIDIA_API_KEY"] == "nvapi-first"


def test_snapshot_never_contains_a_secret(tmp_path):
    env = tmp_path / ".env"
    settings.write({"NVIDIA_API_KEY": "nvapi-supersecretvalue1234"}, env)
    snap = settings.snapshot(env)
    assert "supersecret" not in json.dumps(snap)
    field = next(f for sec in snap["sections"] for f in sec["settings"] if f["key"] == "NVIDIA_API_KEY")
    assert field["is_set"] and field["value"].endswith("1234")


def test_snapshot_flags_environment_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("NVIDIA_MODEL", "from-shell")
    snap = settings.snapshot(tmp_path / ".env")
    flags = {f["key"]: f["overridden"] for sec in snap["sections"] for f in sec["settings"]}
    assert flags["NVIDIA_MODEL"] is True and flags["PLAY_DEVELOPER_ID"] is False


# --------------------------------------------------------------------- setup wizard

def _scripted(answers):
    it = iter(answers)
    return lambda _prompt="": next(it)


def test_setup_wizard_rechecks_a_bad_answer_and_writes_once(tmp_path):
    env, out = tmp_path / ".env", []
    rc = setup_wizard.run(
        input_fn=_scripted(["abc", "123", _sa_key(tmp_path), "z-ai/glm-5.3-flash", "n"]),
        secret_fn=_scripted(["nvapi-key"]), out=out.append, path=env)
    assert rc == 0
    vals = dotenv_values(env)
    assert (vals["PLAY_DEVELOPER_ID"], vals["NVIDIA_API_KEY"], vals["NVIDIA_MODEL"]) == (
        "123", "nvapi-key", "z-ai/glm-5.3-flash")
    assert any(line.startswith("  ✗ ") and "PLAY_DEVELOPER_ID" in line for line in out)
    assert "nvapi-key" not in "\n".join(out)


def test_setup_wizard_cancel_writes_nothing(tmp_path):
    env = tmp_path / ".env"

    def interrupt(_prompt=""):
        raise KeyboardInterrupt

    assert setup_wizard.run(input_fn=interrupt, secret_fn=interrupt, out=lambda *_: None, path=env) == 130
    assert not env.exists()


# --------------------------------------------------------------------- first-run setup

def test_fresh_workspace_needs_all_four_required_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    snap = settings.snapshot(tmp_path / ".env")
    assert snap["ready"] is False
    assert [m["key"] for m in snap["setup_missing"]] == list(settings.REQUIRED)


def test_setup_is_done_once_the_four_are_saved(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    env = tmp_path / ".env"
    assert settings.save_service_account(sa_key_text(), env)["ok"]
    assert settings.apply({"PLAY_DEVELOPER_ID": "7882276190389985202", "NVIDIA_API_KEY": "nvapi-x",
                           "NVIDIA_MODEL": "z-ai/glm-5.3-flash"}, env)["ok"]
    assert settings.setup_missing(env) == [] and settings.snapshot(env)["ready"] is True


def test_a_required_value_from_the_environment_counts(tmp_path, monkeypatch):
    """envfile.collect reads the process environment first, so setup does too."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NVIDIA_MODEL", "from-shell")
    assert "NVIDIA_MODEL" not in [m["key"] for m in settings.setup_missing(tmp_path / ".env")]


def test_uploaded_key_is_stored_owner_only_and_env_points_at_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    env = tmp_path / ".env"
    res = settings.save_service_account(sa_key_text(), env)
    key = tmp_path / "secrets" / "play-service-account.json"
    assert res["ok"] and res["client_email"] == "deploy@p.iam.gserviceaccount.com"
    assert dotenv_values(env)["PLAY_SERVICE_ACCOUNT_JSON"] == "secrets/play-service-account.json"
    assert key.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(key.stat().st_mode) == 0o600


@pytest.mark.parametrize("text", ["not json", json.dumps({"type": "service_account"}),
                                  sa_key_text(private_key="-----BEGIN PRIVATE KEY-----\nbroken\n")])
def test_a_rejected_key_leaves_nothing_behind(tmp_path, monkeypatch, text):
    monkeypatch.chdir(tmp_path)
    res = settings.save_service_account(text, tmp_path / ".env")
    assert res["ok"] is False and res["errors"][0]["key"] == "PLAY_SERVICE_ACCOUNT_JSON"
    assert not (tmp_path / ".env").exists()
    assert list((tmp_path / "secrets").iterdir()) == []


def test_missing_setup_says_whether_something_is_there(tmp_path, monkeypatch):
    """unset = a first run (shown as guidance); invalid = present but refused (shown red)."""
    monkeypatch.chdir(tmp_path)
    env = tmp_path / ".env"
    assert {m["kind"] for m in settings.setup_missing(env)} == {"unset"}
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "play-service-account.json").write_text("{}")
    sa = next(m for m in settings.setup_missing(env) if m["key"] == "PLAY_SERVICE_ACCOUNT_JSON")
    assert sa["kind"] == "invalid" and "not a valid service-account key" in sa["message"]


def test_snapshot_names_the_saved_service_account(tmp_path, monkeypatch):
    """The Credentials screen shows which account the saved key belongs to."""
    monkeypatch.chdir(tmp_path)
    env = tmp_path / ".env"
    assert settings.snapshot(env)["service_account"]["client_email"] is None
    settings.save_service_account(sa_key_text(client_email="old@p.iam.gserviceaccount.com"), env)
    assert settings.snapshot(env)["service_account"]["client_email"] == "old@p.iam.gserviceaccount.com"
    settings.save_service_account(sa_key_text(client_email="new@p.iam.gserviceaccount.com"), env)
    sa = settings.snapshot(env)["service_account"]
    assert sa == {"path": "secrets/play-service-account.json", "client_email": "new@p.iam.gserviceaccount.com"}
