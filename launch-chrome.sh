#!/usr/bin/env bash
# Start a DEDICATED Chrome for CDP attach. Chrome 136+ refuses remote debugging
# on the default profile, so we MUST use a separate --user-data-dir. Sign in to
# play.google.com/console once in the window that opens; the login persists here.
#
# THIS BLOCKS THE TERMINAL (Chrome runs in the foreground). Run it in its OWN
# terminal tab and leave it up, then in ANOTHER tab:
#     PLAY_CDP_PORT=9222 python3 -m playconsole "My App"
#
# You usually DON'T need this: without PLAY_CDP_PORT, `python3 -m playconsole`
# launches its own profile, pops a sign-in window on first run, and goes headless
# after. Use this launcher only if you want one warm browser to attach to.
set -euo pipefail

PORT="${1:-9222}"
PROFILE="${2:-$PWD/secrets/chrome_profile}"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"

mkdir -p "$PROFILE"
exec "$CHROME" \
  --remote-debugging-port="$PORT" \
  --user-data-dir="$PROFILE" \
  --no-first-run --no-default-browser-check \
  "https://play.google.com/console"
