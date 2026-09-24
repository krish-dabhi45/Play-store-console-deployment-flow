"""play-pipeline — the whole Play Console flow behind one command.

    play-pipeline                 the dashboard on http://127.0.0.1:8770; until the
                                  required settings are saved it opens on its setup
    play-pipeline --port 9000     another port (also: PLAY_DASHBOARD_PORT)
    play-pipeline setup           the same settings, asked in the terminal instead
    play-pipeline update          install the newest release (GitHub main) over this one
    play-pipeline --version

The folder you run it in is the workspace: .env, secrets/, output/ and the run
database live there. The pipeline CLIs stay available as `python -m deploy …` and
`python -m playconsole …`. Shipping a new version: RELEASE.md.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from . import __version__, settings, setup_wizard

# Where `update` installs from. No @ref, so pip takes GitHub's default branch
# (`main`) — pushing to main IS releasing (RELEASE.md). The repo is private: only a
# machine that can `git clone` it can install or update.
_REPO = "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git"
_DIST = "play-pipeline"


def _install_kind() -> tuple[str, str]:
    """("installed", "") | ("editable", checkout url) | ("source", "") — the last when
    the code runs from a checkout on PYTHONPATH without being pip-installed.

    pip writes INSTALLER into every install it makes, editable or not; the
    play_pipeline.egg-info a build leaves in a checkout has none, so a checkout is
    never mistaken for an install."""
    from importlib.metadata import PackageNotFoundError, distribution
    try:
        dist = distribution(_DIST)
    except PackageNotFoundError:
        return "source", ""
    if not (dist.read_text("INSTALLER") or "").strip():
        return "source", ""
    try:
        info = json.loads(dist.read_text("direct_url.json") or "{}")
    except ValueError:
        info = {}
    if (info.get("dir_info") or {}).get("editable"):
        return "editable", info.get("url", "")
    return "installed", ""


def _script_dir() -> str | None:
    """The folder pip wrote the `play-pipeline` command into, when that folder is not
    on PATH — else None. Read from the install's RECORD, so it is right for a
    system, --user or venv install alike.

    The Windows install goes through `py`, the launcher python.org adds because its
    installer leaves Python off PATH by default; Python's Scripts folder, where
    pip puts play-pipeline.exe, is then off PATH too, and PowerShell reports
    `play-pipeline` as not recognized.

    Every match on sys.path is searched, not just the first: run from a checkout,
    its play_pipeline.egg-info comes first and lists no script."""
    from importlib.metadata import distributions
    for f in (f for d in distributions(name=_DIST) for f in (d.files or [])):
        name = f.name.lower()
        if name in (_DIST, _DIST + ".exe"):
            folder = os.path.dirname(os.path.abspath(f.locate()))
            on_path = {os.path.normcase(os.path.abspath(p))
                       for p in os.environ.get("PATH", "").split(os.pathsep) if p}
            return None if os.path.normcase(folder) in on_path else folder
    return None


def _path_hint(folder: str) -> str:
    if os.name == "nt":
        fix = ("  [Environment]::SetEnvironmentVariable('Path', "
               f"[Environment]::GetEnvironmentVariable('Path', 'User') + ';{folder}', 'User')")
        shell, fallback = "PowerShell", "py -m play_pipeline"
    else:
        fix = f"  echo 'export PATH=\"{folder}:$PATH\"' >> ~/.zshrc"
        shell, fallback = "Terminal", "python3 -m play_pipeline"
    return (f"The play-pipeline command is installed in {folder}, which is not on PATH, "
            f"so typing `play-pipeline` fails. Add it once ({shell}):\n{fix}\n"
            f"then open a new terminal. Until then, run `{fallback}` instead.")


def update(force: bool) -> int:
    kind, where = _install_kind()
    if kind == "source":
        print("play-pipeline is not pip-installed in this Python — this is a source checkout. "
              "Update it with git (git pull).", file=sys.stderr)
        return 2
    if kind == "editable" and not force:
        print(f"This is an editable install of the checkout at {where}. `update` would replace it "
              "with a snapshot of GitHub main, and edits in that checkout would silently stop "
              "taking effect. Update the checkout with git instead, or pass --force.", file=sys.stderr)
        return 2
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", _REPO]
    print("$ " + " ".join(cmd), flush=True)
    rc = subprocess.call(cmd)
    if rc:
        print(f"update failed (pip exit {rc}). The repo is private: this machine must be able to "
              f"`git clone {_REPO.removeprefix('git+')}`.", file=sys.stderr)
        return rc
    new = subprocess.run([sys.executable, "-m", "play_pipeline", "--version"],
                         capture_output=True, text=True).stdout.strip()
    print(f"was play-pipeline {__version__}, now {new or '?'}")
    if new == f"play-pipeline {__version__}":
        print("Same version as before: main has no newer release, or pip reused a cached build "
              "(RELEASE.md, step 9).")
    print("Restart any running dashboard — it still runs the code it started with.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="play-pipeline", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Google Play Console deployment flow: create the app, App content, "
                    "store listing and release, driven from a local dashboard.",
        epilog="Run it from the folder that should hold .env, secrets/ and output/.")
    p.add_argument("--version", action="version", version=f"play-pipeline {__version__}")
    p.add_argument("--host", default=os.environ.get("PLAY_DASHBOARD_HOST", "127.0.0.1"),
                   help="interface to serve on (default 127.0.0.1 — this machine only)")
    p.add_argument("--port", type=int, default=int(os.environ.get("PLAY_DASHBOARD_PORT", "8770")),
                   help="dashboard port (default 8770)")
    p.add_argument("--no-browser", action="store_true", help="do not open the dashboard in a browser")
    sub = p.add_subparsers(dest="command", metavar="{setup,update}")
    sub.add_parser("setup", help="set the .env in the terminal instead of the dashboard")
    up = sub.add_parser("update", help="install the newest release from GitHub main")
    up.add_argument("--force", action="store_true", help="update even an editable (dev checkout) install")

    # stderr, before parse_args: `--version` exits inside it, and `update` reads the
    # version from stdout.
    folder = _script_dir()
    if folder:
        print(_path_hint(folder), file=sys.stderr)
    a = p.parse_args(argv)

    if a.command == "setup":
        return setup_wizard.run()
    if a.command == "update":
        return update(a.force)

    # The dashboard asks for the required settings (its setup screen opens on load
    # until they are saved); the terminal only says what is missing and where.
    missing = settings.setup_missing()
    if missing:
        print(f"Setup needed in {settings.env_path().resolve()}: "
              f"{', '.join(m['key'] for m in missing)} — the dashboard opens on its setup screen.")

    from deploy.dashboard.server import serve
    return serve(a.host, a.port, open_browser=not a.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
