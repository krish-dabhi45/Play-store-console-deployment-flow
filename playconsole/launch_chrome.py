"""Start a DEDICATED Chrome with the CDP debug port, on Windows or macOS.

Why dedicated: Chrome 136+ ignores --remote-debugging-port on the default
profile (Google's anti-cookie-theft hardening), so the port only works against a
non-default --user-data-dir. You sign in to the Play Console in this window ONCE;
the profile persists, so login recurs only when Google actually expires it.

    python -m playconsole.launch_chrome                 # port 9222, ./secrets/chrome_profile
    python -m playconsole.launch_chrome --port 9333 --profile /tmp/pc

Leave it running, then in another shell:
    PLAY_CDP_PORT=9222 python -m playconsole "My New App"

This does NOT log in for you and does NOT drive anything — it only opens Chrome.
Chrome is launched detached, so this command returns immediately.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

_CONSOLE_URL = "https://play.google.com/console"


def find_chrome() -> str:
    """Absolute path to a Chrome/Chromium binary, or raise. $CHROME_BINARY wins."""
    override = os.environ.get("CHROME_BINARY")
    if override and Path(override).exists():
        return override

    candidates: list[str] = []
    if sys.platform == "darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    elif sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pfx86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        candidates = [
            rf"{pf}\Google\Chrome\Application\chrome.exe",
            rf"{pfx86}\Google\Chrome\Application\chrome.exe",
            rf"{local}\Google\Chrome\Application\chrome.exe",
        ]
    else:  # Linux / other — best effort via PATH
        for name in ("google-chrome", "google-chrome-stable", "chromium",
                     "chromium-browser"):
            p = shutil.which(name)
            if p:
                return p

    for c in candidates:
        if c and Path(c).exists():
            return c
    raise FileNotFoundError(
        "Chrome not found. Install Google Chrome, or set CHROME_BINARY to its "
        "full path (e.g. the chrome.exe / 'Google Chrome' binary).")


def launch(port: int, profile: str) -> subprocess.Popen:
    """Start Chrome detached with the debug port + dedicated profile, on the
    console URL. Returns the Popen (the process outlives this program)."""
    chrome = find_chrome()
    prof = Path(profile).expanduser()
    prof.mkdir(parents=True, exist_ok=True)
    args = [
        chrome,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={prof}",
        "--no-first-run",
        "--no-default-browser-check",
        _CONSOLE_URL,
    ]
    # Detach so this launcher can exit while Chrome keeps running.
    if sys.platform.startswith("win"):
        DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        return subprocess.Popen(args, creationflags=DETACHED, close_fds=True)
    return subprocess.Popen(args, start_new_session=True, close_fds=True)


def main() -> None:
    p = argparse.ArgumentParser(
        prog="playconsole.launch_chrome",
        description="Open a dedicated debug-port Chrome for the create flow to attach to.")
    p.add_argument("--port", type=int, default=int(os.environ.get("PLAY_CDP_PORT", 9222)))
    p.add_argument("--profile", default=os.environ.get(
        "PLAY_CHROME_PROFILE_DIR", "secrets/chrome_profile"))
    a = p.parse_args()
    try:
        launch(a.port, a.profile)
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"Chrome started on debug port {a.port} (profile: {a.profile}).\n"
          f"Sign in to the Play Console in that window, then run:\n"
          f"  PLAY_CDP_PORT={a.port} python -m playconsole \"My New App\"")


if __name__ == "__main__":
    main()
