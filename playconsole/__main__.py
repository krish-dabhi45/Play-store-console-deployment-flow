"""CLI: create a Play Console app shell and print its numeric app id to stdout.

Everything can live in .env, so the whole command is just:

    python -m playconsole

Any value may still be overridden on the command line:

    python -m playconsole "sample test app" --paid --game

It drives the real "Create app" screen in your signed-in Chrome (types the name,
picks App/Game and Free/Paid, ticks both declaration checkboxes, clicks Create)
and returns the new numeric app id. Google provisions the whole app server-side as
part of that one submit, so there is no half-created state.

Exit 0 + the app id on success; exit 1/2 + a message on stderr on failure.
"""
from __future__ import annotations

import argparse
import sys

import nodriver as uc  # provides the event loop nodriver expects

from .config import ConfigError, load_config
from .create_app import PlayConsoleError, SessionExpired, create_app


def main() -> None:
    p = argparse.ArgumentParser(
        prog="playconsole", description="Create a Google Play Console app shell.")
    p.add_argument("app_name", nargs="?",
                   help="app display name (else PLAY_APP_NAME from .env)")
    p.add_argument("--game", action="store_true", help="register as a game (overrides .env)")
    p.add_argument("--paid", action="store_true", help="paid app (overrides .env)")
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
        app_id = uc.loop().run_until_complete(create_app(
            cfg, app_name=app_name, is_game=is_game, is_free=is_free))
    except SessionExpired as e:
        # No login automation by design — the browser must already be signed in.
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    except PlayConsoleError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    print(app_id)


if __name__ == "__main__":
    main()
