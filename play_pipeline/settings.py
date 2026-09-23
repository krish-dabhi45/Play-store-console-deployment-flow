"""The .env the tool runs on: its template, reading it, and validated writing.

One module behind both `play-pipeline setup` (terminal) and the dashboard's
Settings card, so the two cannot disagree about a key, its meaning or its check.

The template (env.example, shipped inside this package) is the single list of
settings. Every key the code reads is in it and every key in it is read by the
code (tests/test_settings.py pins both directions), and a key's description is the
comment written above it there — nothing here restates it.

The .env lives in the folder the tool runs from (PLAY_ENV overrides the path).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

TEMPLATE = Path(__file__).with_name("env.example")

# Keys a full dashboard run cannot do without, and the step that fails without each.
REQUIRED = {
    "PLAY_DEVELOPER_ID": "creating the app and pushing App content (playconsole)",
    "PLAY_SERVICE_ACCOUNT_JSON": "plan and deploy (androidpublisher API)",
    "NVIDIA_API_KEY": "manufacture (the LLM that writes the store listing)",
    "NVIDIA_MODEL": "manufacture (the LLM that writes the store listing)",
}
SECRET = {"NVIDIA_API_KEY"}            # never sent back to the browser, never echoed

_KEY_LINE = re.compile(r"^(#\s*)?([A-Z][A-Z0-9_]*)=(.*)$")
_SECTION = re.compile(r"^#\s*---\s*(.+?)[\s-]*$")


@dataclass(frozen=True)
class Setting:
    key: str
    default: str        # the template's value; "" = unset
    doc: str            # the template's comment above the key, plus its inline comment
    section: str


def env_path() -> Path:
    return Path(os.environ.get("PLAY_ENV", ".env"))


# --------------------------------------------------------------------- template

def _split_value(rest: str) -> tuple[str, str]:
    """`value   # comment` -> (value, comment), the way python-dotenv reads a line."""
    s = rest.strip()
    if s[:1] in ('"', "'"):
        quote, i = s[0], 1
        while i < len(s) and s[i] != quote:
            i += 2 if (s[i] == "\\" and quote == '"') else 1
        tail = s[i + 1:]
        hash_at = tail.find("#")
        return s[1:i], (tail[hash_at + 1:].strip() if hash_at >= 0 else "")
    m = re.search(r"\s+#", s)                  # dotenv: whitespace then "#" starts a comment
    return (s[:m.start()], s[m.end():].strip()) if m else (s, "")


def template() -> list[Setting]:
    out: list[Setting] = []
    doc: list[str] = []
    section = "General"
    for raw in TEMPLATE.read_text().splitlines():
        line = raw.strip()
        if not line:
            doc = []
            continue
        head = _SECTION.match(line)
        if head:
            section, doc = head.group(1), []
            continue
        key = _KEY_LINE.match(line)
        if key:
            value, inline = _split_value(key.group(3))
            out.append(Setting(key.group(2), value, " ".join(doc + ([inline] if inline else [])), section))
            doc = []
        elif line.startswith("#"):
            doc.append(line.lstrip("#").strip())
    return out


def keys() -> list[str]:
    return [s.key for s in template()]


# --------------------------------------------------------------------- reading

def current(path: Path | None = None) -> dict[str, str]:
    """The .env's values exactly as the tool reads them (python-dotenv), "" when unset."""
    from dotenv import dotenv_values
    path = path or env_path()
    raw = dotenv_values(path) if path.is_file() else {}
    return {k: (raw.get(k) or "") for k in keys()}


def starting_values(path: Path | None = None) -> dict[str, str]:
    """The values the .env holds now — or, when it does not exist yet, the values it
    will hold once created (it is created from the template)."""
    path = path or env_path()
    return current(path if path.is_file() else TEMPLATE)


def overridden() -> list[str]:
    """Keys set in the process environment: envfile.collect reads those instead of
    the .env, so editing the .env value changes nothing while they are set."""
    return [k for k in keys() if k in os.environ]


def mask(value: str) -> str:
    return "" if not value else ("•" * 8 + value[-4:] if len(value) > 8 else "•" * 8)


# --------------------------------------------------------------------- checking

def _service_account_problem(path_value: str) -> str | None:
    p = Path(path_value).expanduser()
    if not p.is_file():
        return f"no file at {p.resolve()}"
    try:
        info = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        return f"{p} is not readable JSON: {e}"
    if not isinstance(info, dict) or info.get("type") != "service_account" or not info.get("client_email"):
        return (f"{p} is not a service-account key (needs \"type\": \"service_account\" and "
                "\"client_email\") — download a JSON key for the service account in Google Cloud Console")
    return None


def check(values: dict[str, str]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(errors, warnings) for a full set of proposed values.

    errors: a value every command refuses at startup (the same ConfigError the CLI
    raises) — saving is blocked. warnings: a REQUIRED key left empty, or a
    service-account path with no usable key behind it; the tool starts, and the
    named step fails until it is fixed — saving is allowed, since a partial setup
    is a valid first step."""
    from deploy.config import ConfigError, _ENV as DEPLOY_ENV, config_from
    from playconsole.config import Config as ConsoleConfig, _ENV as CONSOLE_ENV

    errors: list[tuple[str, str]] = []
    for k, v in values.items():
        if "\n" in v or "\r" in v:
            errors.append((k, "must be a single line"))
        if "${" in v:
            # python-dotenv expands ${NAME} in every value, quoted or not, so the
            # tool would read something other than what was typed.
            errors.append((k, "cannot contain ${ — python-dotenv would replace ${…} with an environment variable"))

    # The same {field: value} shape envfile.collect builds: empty = unset = default.
    deploy_raw = {f: values[var] for f, var in DEPLOY_ENV.items() if values.get(var)}
    try:
        config_from(deploy_raw)
    except ConfigError as e:
        errors += e.problems

    console_raw = {f: values[var] for f, var in CONSOLE_ENV.items() if values.get(var)}
    console_raw.setdefault("developer_id", "0")        # empty = missing (below), not an error here
    try:
        ConsoleConfig(**console_raw)
    except ValidationError as e:
        for err in e.errors():
            var = CONSOLE_ENV.get(str(err["loc"][0]), str(err["loc"][0])) if err["loc"] else "config"
            if (var, err["msg"].removeprefix("Value error, ")) not in errors:
                errors.append((var, err["msg"].removeprefix("Value error, ")))

    warnings = [(k, f"not set — needed for {why}") for k, why in REQUIRED.items() if not values.get(k)]
    sa = values.get("PLAY_SERVICE_ACCOUNT_JSON", "")
    if sa:
        problem = _service_account_problem(sa)
        if problem:
            warnings.append(("PLAY_SERVICE_ACCOUNT_JSON", f"{problem} — plan and deploy fail until it is fixed"))
    return errors, warnings


# --------------------------------------------------------------------- writing

def _quote(value: str) -> str:
    if re.fullmatch(r"[^\s#'\"\\$]+", value):
        return value
    # Double quotes, every backslash and quote escaped: python-dotenv decodes \\ and
    # \" back, and since no other backslash survives, no \n / \t sequence is invented.
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _line(key: str, value: str, inline: str) -> str:
    if not value:
        # Never `KEY=   # note`: python-dotenv reads that as the value "# note".
        return f"{key}="
    return f"{key}={_quote(value)}" + (f"   # {inline}" if inline else "")


def write(updates: dict[str, str], path: Path | None = None) -> Path:
    """Set each key in the .env, creating it from the template when it is missing.

    Every other line (comments, order, unknown keys) is kept. An active `KEY=` line
    is rewritten in place, keeping its inline comment; a key present only as the
    template's commented-out example (`# KEY=…`) is uncommented where it stands; a
    key in neither is appended. Written atomically, owner-only (it holds API keys)."""
    path = path or env_path()
    lines = (path.read_text() if path.is_file() else TEMPLATE.read_text()).splitlines()
    pending, done = dict(updates), set()

    for i, raw in enumerate(lines):                              # 1. active lines (every
        m = _KEY_LINE.match(raw.strip())                         #    copy: dotenv reads the last)
        if m and not m.group(1) and m.group(2) in pending:
            lines[i] = _line(m.group(2), pending[m.group(2)], _split_value(m.group(3))[1])
            done.add(m.group(2))
    pending = {k: v for k, v in pending.items() if k not in done}
    for i, raw in enumerate(lines):                              # 2. commented examples
        m = _KEY_LINE.match(raw.strip())
        if m and m.group(1) and pending.get(m.group(2)):
            key = m.group(2)
            lines[i] = _line(key, pending.pop(key), _split_value(m.group(3))[1])
    lines += [_line(k, v, "") for k, v in pending.items() if v]  # 3. new keys

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def apply(submitted: dict[str, str], path: Path | None = None) -> dict:
    """Validate and save a submission (dashboard Settings / setup). A SECRET left
    blank keeps its saved value. Unknown keys are refused. Nothing is written when
    any value is invalid."""
    path = path or env_path()
    known = set(keys())
    unknown = sorted(set(submitted) - known)
    if unknown:
        return {"ok": False, "errors": [{"key": k, "message": "not a setting this tool reads"} for k in unknown]}
    saved = starting_values(path)
    proposed = dict(saved)
    for k, v in submitted.items():
        v = "" if v is None else str(v).strip()
        if k in SECRET and not v:
            continue
        proposed[k] = v
    errors, warnings = check(proposed)
    if errors:
        return {"ok": False, "errors": [{"key": k, "message": m} for k, m in errors]}
    changed = [k for k in proposed if proposed[k] != saved.get(k, "")]
    if changed or not path.is_file():
        write({k: proposed[k] for k in changed}, path)
    return {"ok": True, "path": str(path.resolve()), "changed": changed,
            "warnings": [{"key": k, "message": m} for k, m in warnings]}


def snapshot(path: Path | None = None) -> dict:
    """What the Settings card shows: every setting grouped as in the template, the
    saved value (a SECRET only as a mask), and the current problems."""
    path = path or env_path()
    vals = starting_values(path)
    errors, warnings = check(vals)
    env_set = set(overridden())
    sections: list[dict] = []
    for s in template():
        if not sections or sections[-1]["name"] != s.section:
            sections.append({"name": s.section, "settings": []})
        v = vals.get(s.key, "")
        sections[-1]["settings"].append({
            "key": s.key, "doc": s.doc, "default": s.default,
            "value": mask(v) if s.key in SECRET else v, "is_set": bool(v),
            "secret": s.key in SECRET, "required": REQUIRED.get(s.key),
            "overridden": s.key in env_set})
    return {"path": str(path.resolve()), "exists": path.is_file(), "sections": sections,
            "errors": [{"key": k, "message": m} for k, m in errors],
            "warnings": [{"key": k, "message": m} for k, m in warnings]}
