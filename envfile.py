"""Reading .env, shared by both packages (playconsole/ and deploy/).

The .env FILE is read into a local mapping (dotenv_values — never mutates
os.environ), and a real environment variable overrides the file.

Both packages had their own copy of this; the copies had drifted (one kept
empty-string values and let them override a model default, the other dropped
them). This one drops them: `PLAY_CDP_HOST=` in a .env means "not set", not
"set to the empty string".
"""
from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import dotenv_values
except ImportError:  # pragma: no cover
    dotenv_values = None


def collect(env_path: str, fields: dict[str, str]) -> dict[str, str]:
    """Map {model field: ENV VAR NAME} to {model field: value}.

    Real environment variables win over the file. Values that are unset or empty
    are left out entirely, so the model's own default applies."""
    file_map: dict[str, str] = {}
    if dotenv_values and Path(env_path).is_file():
        file_map = {k: v for k, v in dotenv_values(env_path).items() if v is not None}
    out: dict[str, str] = {}
    for field, var in fields.items():
        value = os.environ.get(var, file_map.get(var))
        if value not in (None, ""):
            out[field] = value
    return out
