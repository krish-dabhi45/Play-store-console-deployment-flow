"""`play-pipeline setup` — create or edit this folder's .env, question by question.

Asks the REQUIRED keys first, then offers the rest (they keep working defaults and
can also be changed later from the dashboard's Settings card). Each answer is
checked on the spot with the same checks the dashboard uses (settings.check), and
the file is written once, at the end, through settings.apply — Ctrl+C before that
writes nothing.
"""
from __future__ import annotations

import getpass
from pathlib import Path

from . import settings


def run(input_fn=input, secret_fn=getpass.getpass, out=print, path: Path | None = None) -> int:
    path = path or settings.env_path()
    exists = path.is_file()
    base = settings.starting_values(path)
    values = dict(base)
    by_key = {s.key: s for s in settings.template()}

    out(f"{'Editing' if exists else 'Creating'} {path.resolve()}")
    out("Enter keeps the value in [brackets]; '-' clears it. Ctrl+C cancels without writing anything.")

    def ask(key: str) -> None:
        s, why = by_key[key], settings.REQUIRED.get(key)
        out(f"\n{key}" + (f"   (required — {why})" if why else ""))
        if s.doc:
            out(f"  {s.doc}")
        while True:
            cur = values[key]
            if key in settings.SECRET:
                raw = secret_fn(f"  value [{settings.mask(cur) or 'not set'}]: ")
            else:
                raw = input_fn(f"  value [{cur}]: ")
            raw = raw.strip()
            new = "" if raw == "-" else (raw or cur)
            errors, warnings = settings.check({**values, key: new})
            mine = [m for k, m in errors if k == key]
            if mine:
                out("  ✗ " + "; ".join(mine))
                continue
            values[key] = new
            for k, m in warnings:
                if k == key:
                    out(f"  ! {m}")
            return

    try:
        for key in settings.REQUIRED:
            ask(key)
        rest = [k for k in by_key if k not in settings.REQUIRED]
        more = input_fn(f"\nReview the other {len(rest)} settings now? They start with working defaults "
                        "and can be changed later in the dashboard (Settings). [y/N] ")
        if more.strip().lower() in ("y", "yes"):
            section = None
            for key in rest:
                if by_key[key].section != section:
                    section = by_key[key].section
                    out(f"\n── {section} ──")
                ask(key)
    except (KeyboardInterrupt, EOFError):
        out("\nsetup cancelled — nothing written.")
        return 130

    result = settings.apply({k: v for k, v in values.items() if v != base[k]}, path)
    if not result["ok"]:
        for e in result["errors"]:
            out(f"✗ {e['key']}: {e['message']}")
        return 1
    out(f"\nSaved {result['path']}" + (f" — {len(result['changed'])} setting(s) changed." if result["changed"] else " — no changes."))
    for w in result["warnings"]:
        out(f"! {w['key']}: {w['message']}")
    return 0
