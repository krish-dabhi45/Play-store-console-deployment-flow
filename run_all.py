#!/usr/bin/env python3
"""Run every check in this repo.

There are three layers, and pytest by itself runs only the first:

  1. the pytest suite under tests/ — all offline: the LLM and androidpublisher
     are faked, so nothing is spent and nothing is published.
  2. tests/verify_llm_smoke.py — a standalone script that starts a real HTTP
     server speaking NVIDIA's wire format and drives the real CLI against it
     over TCP. It defines no test_ functions, so `pytest tests` collects ZERO
     tests from it: it runs only when invoked directly, which is what this
     file does.
  3. the PLAY_LIVE_DRYRUN test in tests/deploy/test_apply_dryrun.py, which
     opens a REAL edit against Google and deletes it without committing. It
     needs a .env with a working service account on a TEST package AND
     PLAY_LIVE_SPEC pointing at a spec file, so it is skipped unless you ask
     for it with --live.

    ./run_all.py                              layers 1 and 2 (offline, ~5s)
    PLAY_LIVE_SPEC=spec.json ./run_all.py --live       also layer 3
    ./run_all.py -x -k plan                   unrecognised args go to pytest

Exits 0 only if every layer that ran passed.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def layer(label: str, argv: list[str], env: dict[str, str]) -> tuple[str, int, float]:
    print(f"\n===== {label} =====", flush=True)
    started = time.monotonic()
    code = subprocess.run(argv, cwd=ROOT, env=env).returncode
    return label, code, time.monotonic() - started


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="run_all.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true",
                    help="also run the real-Google dry run (opens and deletes a real edit; "
                         "needs a .env with a service account on a TEST package and "
                         "PLAY_LIVE_SPEC=<path to a spec>)")
    args, pytest_args = ap.parse_known_args()

    env = dict(os.environ)
    if args.live:
        # Checked here, not left to the test: without it the test dies on a bare
        # KeyError several seconds in, which reads like a broken suite.
        spec = env.get("PLAY_LIVE_SPEC")
        if not spec:
            print("--live needs PLAY_LIVE_SPEC=<path to a spec on a TEST package>, "
                  "and a .env whose service account can reach it.", file=sys.stderr)
            return 2
        # Existence is checked here too: the test opens the path directly, so a
        # missing file dies as a bare FileNotFoundError inside pytest — the same
        # "reads like a broken suite" failure the check above exists to prevent.
        if not Path(spec).is_file():
            print(f"--live: PLAY_LIVE_SPEC={spec} does not exist. Manufacture one first "
                  f"(python -m deploy manufacture --input <play.json>) and point at it.",
                  file=sys.stderr)
            return 2
        # Same reason: the test builds the client directly, so a missing key dies
        # as a CredentialError inside pytest and reports a RED suite for what is
        # really "you have not set the live layer up yet".
        from deploy.config import load_config          # resolves .env exactly as the CLI does
        key = load_config().service_account_json
        if not key.strip() or not Path(key).is_file():
            print(f"--live: no service-account key — PLAY_SERVICE_ACCOUNT_JSON="
                  f"{key or '(unset)'} is not a file. The live layer opens a REAL edit on "
                  f"Google, so it needs a key whose SA is invited to that TEST package.",
                  file=sys.stderr)
            return 2
        env["PLAY_LIVE_DRYRUN"] = "1"

    results = [
        layer("pytest suite (offline)",
              [sys.executable, "-m", "pytest", "tests", "-q", *pytest_args], env),
        # Runs even if pytest failed: it exercises a different path (a real
        # socket and a real subprocess CLI) and takes ~2s, so the full picture
        # is worth more than stopping early.
        layer("llm smoke: real socket, real CLI",
              [sys.executable, "tests/verify_llm_smoke.py"], env),
    ]

    width = max(len(name) for name, _, _ in results)
    print("\n===== summary =====")
    for name, code, secs in results:
        verdict = "PASS" if code == 0 else f"FAIL (exit {code})"
        print(f"  {name:<{width}}  {secs:5.1f}s  {verdict}")

    if not args.live:
        print("\n  not run: the real-Google dry run — ./run_all.py --live")

    failed = [name for name, code, _ in results if code != 0]
    if failed:
        print(f"\nFAILED: {', '.join(failed)}")
        return 1
    print("\nall layers passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())