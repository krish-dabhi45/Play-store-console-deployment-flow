#!/usr/bin/env bash
# Start a DEDICATED Chrome for CDP attach. Chrome 136+ refuses remote debugging
# on the default profile, so we MUST use a separate --user-data-dir. Sign in to
# play.google.com/console once in the window that opens; the login persists here.
# Leave this running, then: PLAY_CDP_PORT=9222 python -m playconsole "My App"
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
