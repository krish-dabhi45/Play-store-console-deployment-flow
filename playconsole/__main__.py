"""CLI: create a Play Console app shell and print its numeric app id to stdout.

Everything can live in .env, so the whole command is just:

    python -m playconsole

Any value may still be overridden on the command line:

    python -m playconsole "My App" --package com.me.app --language en-GB

By default it creates the app by calling createAppV2 directly inside your
signed-in Chrome (no form-filling). --form uses the older nodriver form flow.

Exit 0 + the app id on success; exit 1/2 + a message on stderr on failure.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from .config import load_config
from .create_direct import (
    PlayConsoleError,
    QuotaCooldown,
    SessionExpired,
    SetupIncomplete,
    create_app_direct,
)


def main() -> None:
    p = argparse.ArgumentParser(
        prog="playconsole", description="Create a Google Play Console app shell.")
    p.add_argument("app_name", nargs="?",
                   help="app display name (else PLAY_APP_NAME from .env)")
    p.add_argument("--package", help="package name, e.g. com.me.app (optional)")
    p.add_argument("--game", action="store_true", help="register as a game (overrides .env)")
    p.add_argument("--paid", action="store_true", help="paid app (overrides .env)")
    p.add_argument("--language", help="default language, e.g. en-US (overrides .env)")
    p.add_argument("--form", action="store_true",
                   help="use the nodriver form flow instead of the direct API call")
    p.add_argument("--force", action="store_true",
                   help="skip the local quota cooldown guard (use only if you know "
                        "the per-account createAppV2 quota has reset)")
    p.add_argument("--env", default=".env", help="path to the .env file")
    a = p.parse_args()

    try:
        cfg = load_config(a.env)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    # CLI overrides .env; .env supplies the default so a bare run works.
    app_name = a.app_name or cfg.app_name
    if not app_name:
        print("error: no app name — pass it as an argument or set PLAY_APP_NAME in "
              ".env", file=sys.stderr)
        sys.exit(2)
    is_game = a.game or cfg.is_game
    is_free = cfg.is_free and not a.paid
    try:
        if a.form:
            import nodriver as uc
            from .create_app import create_app
            app_id = uc.loop().run_until_complete(create_app(
                cfg, app_name=app_name, language=a.language,
                is_game=is_game, is_free=is_free))
        else:
            app_id = asyncio.run(create_app_direct(
                cfg, app_name=app_name, language=a.language, package=a.package,
                is_game=is_game, is_free=is_free, force=a.force))
    except QuotaCooldown as e:
        # Refused locally BEFORE contacting Google — no attempt was spent, no app
        # created. Exit 4 so callers can tell a self-imposed cooldown from a real
        # failure (1) or a session problem (2).
        print(f"error: {e}", file=sys.stderr)
        sys.exit(4)
    except SessionExpired as e:
        # No login automation by design — the browser must already be signed in.
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    except SetupIncomplete as e:
        # The app WAS created; only a follow-up setup step didn't finish. Print the id
        # to stdout so it isn't lost, warn on stderr, exit 3 (distinct from a real
        # create failure) so callers can tell "created but incomplete" from "failed".
        print(f"warning: {e}", file=sys.stderr)
        print(e.app_id)
        sys.exit(3)
    except PlayConsoleError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    print(app_id)


if __name__ == "__main__":
    main()
