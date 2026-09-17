"""CLI: create a new Play Console app and print its numeric app id to stdout.

    python -m playconsole "My App" --package com.me.app [--language en-GB]
    python -m playconsole            # name/package from PLAY_APP_NAME/PLAY_APP_PACKAGE

Checks the package with the console's availability call, then calls createAppV2 +
Play App Signing + Play Integrity inside your signed-in Chrome, then waits until
the app's dashboard data loads (GET apps/<id>/setup → 200). --form fills in the
real form instead. See GUIDE.md for the exact requests.

Exit codes: 0 ready (id on stdout) · 3 created but not fully ready (id on stdout)
· 1 not created, or "MAY have been created" (read the message) · 2 config /
Chrome / sign-in problem · 4 refused by the local cooldown guard (nothing sent).
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from .cdp import CdpError
from .config import ConfigError, load_config
from .create_app import (
    PlayConsoleError,
    QuotaCooldown,
    SessionExpired,
    SetupIncomplete,
    create_app_direct,
    create_app_form,
    dashboard_url,
)


def main() -> None:
    p = argparse.ArgumentParser(
        prog="playconsole", description="Create a Google Play Console app shell.")
    p.add_argument("app_name", nargs="?",
                   help="app display name (else PLAY_APP_NAME from .env)")
    p.add_argument("--package",
                   help="package name, e.g. com.me.app (else PLAY_APP_PACKAGE from .env; "
                        "required)")
    p.add_argument("--game", action="store_true", help="register as a game (overrides .env)")
    p.add_argument("--paid", action="store_true", help="paid app (overrides .env)")
    p.add_argument("--language", help="default language, e.g. en-US (overrides .env)")
    p.add_argument("--form", action="store_true",
                   help="fill in the real create form instead of calling the "
                        "endpoints directly (fallback; supports --game/--paid)")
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
    package = a.package or cfg.package_name
    is_game = a.game or cfg.is_game
    is_free = cfg.is_free and not a.paid
    try:
        if a.form:
            import nodriver as uc
            app_id = uc.loop().run_until_complete(create_app_form(
                cfg, app_name=app_name, package=package, language=a.language,
                is_game=is_game, is_free=is_free, force=a.force))
        else:
            app_id = asyncio.run(create_app_direct(
                cfg, app_name=app_name, language=a.language, package=package,
                is_game=is_game, is_free=is_free, force=a.force))
    except QuotaCooldown as e:
        # Refused locally BEFORE contacting Google — no attempt was spent, no app
        # created. Exit 4 so callers can tell a self-imposed cooldown from a real
        # failure (1) or a session problem (2).
        print(f"error: {e}", file=sys.stderr)
        sys.exit(4)
    except CdpError as e:
        # Could not reach/attach to Chrome — raised before any request is sent.
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    except SessionExpired as e:
        # No login automation by design — the browser must already be signed in.
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    except SetupIncomplete as e:
        # The app WAS created; only a follow-up setup step didn't finish. Print the id
        # to stdout so it isn't lost, warn on stderr, exit 3 (distinct from a real
        # create failure) so callers can tell "created but incomplete" from "failed".
        print(f"warning: {e}", file=sys.stderr)
        print(f"dashboard: {dashboard_url(cfg, e.app_id)}", file=sys.stderr)
        print(e.app_id)
        sys.exit(3)
    except PlayConsoleError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"ready: {dashboard_url(cfg, app_id)}", file=sys.stderr)
    print(app_id)


if __name__ == "__main__":
    main()
