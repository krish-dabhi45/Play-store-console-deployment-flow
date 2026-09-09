"""CLI: create a Play Console app shell and print its numeric app id to stdout.

    python -m playconsole "My New App"
    python -m playconsole "My Game" --game --paid --language en-GB

Exit 0 + the app id on success; exit 1 + a message on stderr on failure.
"""
from __future__ import annotations

import argparse
import sys

import nodriver as uc  # provides the event loop nodriver expects

from .config import load_config
from .create_app import PlayConsoleError, SessionExpired, create_app


def main() -> None:
    p = argparse.ArgumentParser(
        prog="playconsole", description="Create a Google Play Console app shell.")
    p.add_argument("app_name", help="the app's display name")
    p.add_argument("--game", action="store_true", help="register as a game (default: app)")
    p.add_argument("--paid", action="store_true", help="paid app (default: free)")
    p.add_argument("--language", help="default language, e.g. en-US (overrides .env)")
    p.add_argument("--env", default=".env", help="path to the .env file")
    a = p.parse_args()

    cfg = load_config(a.env)
    try:
        app_id = uc.loop().run_until_complete(create_app(
            cfg, app_name=a.app_name, language=a.language,
            is_game=a.game, is_free=not a.paid))
    except SessionExpired as e:
        # Only reachable when session_capture is off (e.g. CI) — otherwise
        # create_app pops a sign-in window and retries.
        print(f"error: {e}. Sign in once (PLAY_SESSION_CAPTURE=1, visible run) or "
              f"attach to a logged-in Chrome.", file=sys.stderr)
        sys.exit(2)
    except PlayConsoleError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    print(app_id)


if __name__ == "__main__":
    main()
