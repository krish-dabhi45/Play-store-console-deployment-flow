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
import time

from . import __version__, settings, setup_wizard

# Where `update` installs from. No @ref, so pip takes GitHub's default branch
# (`main`) — pushing to main IS releasing (RELEASE.md). The repo is private: only a
# machine that can `git clone` it can install or update.
_REPO = "git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git"
_DIST = "play-pipeline"
_ON_WINDOWS = os.name == "nt"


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


def _in_user_site() -> bool:
    """Is the running install in this user's site-packages (`pip install --user`, or
    pip's own fallback when the interpreter's site-packages is not writable)? Then
    the upgrade must go there too: without --user pip removed the user copy, put
    the new one in the interpreter's site-packages and deleted the command the user
    types (~/Library/Python/3.14/bin/play-pipeline on macos-latest, run 35986963780)."""
    import site
    from importlib.metadata import PackageNotFoundError, distribution
    if not site.ENABLE_USER_SITE:              # venvs and -s: there is no user site
        return False
    try:
        where = str(distribution(_DIST).locate_file(""))
    except PackageNotFoundError:
        return False
    same = lambda a, b: os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    return same(where, site.getusersitepackages())


def _launcher_exe() -> str | None:
    """Windows: the play-pipeline.exe pip wrote, from the install's RECORD."""
    from importlib.metadata import distributions
    for f in (f for d in distributions(name=_DIST) for f in (d.files or [])):
        if f.name.lower() == _DIST + ".exe":
            return os.path.abspath(f.locate())
    return None


def _delete_access_error(path: str) -> int:
    """Windows: 0 if `path` could be moved or deleted now, else the Win32 error.
    Asks CreateFileW for DELETE access while sharing everything: exactly what
    pip's uninstall needs (it moves the file), and refused with WinError 32 only
    while another handle holds the file without delete sharing. Nothing is
    changed. Python's open() cannot tell this: it goes through the C runtime,
    which reports errno 13 with no winerror for "in use" and "no permission" alike
    (measured on windows-latest, 2026-09-24)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    delete, share_all, open_existing = 0x00010000, 0x7, 3
    handle = k32.CreateFileW(path, delete, share_all, None, open_existing, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        return ctypes.get_last_error()
    k32.CloseHandle(handle)
    return 0


def _in_use(path: str) -> bool:
    """True while a process runs the .exe (ERROR_SHARING_VIOLATION, 32), the error
    pip's uninstall hit. Access denied (5) and the rest are not "in use"; pip
    reports those itself."""
    return _delete_access_error(path) == 32


def _quoted(path: str) -> str:
    return f'"{path}"' if " " in path else path


def _windows_lock_refusal(exe: str | None) -> str | None:
    """Why pip must not start, or None. pip moves play-pipeline.exe during an
    upgrade. This process no longer holds it (play_pipeline._drop_launcher_zip),
    and a running .exe that no Python process holds open can be moved. Another
    process can still hold it: a dashboard or run started by play-pipeline 0.0.5 or
    older, whose metadata lookups kept the .exe open. pip would then remove the
    package from site-packages and fail on the .exe, so this is checked first and a
    refusal changes nothing."""
    if not exe or not _in_use(exe):
        return None
    return (f"Nothing was changed. {exe} is held open by another process: a dashboard or "
            "run started by play-pipeline 0.0.5 or older. Windows cannot move a file that "
            "is held open. Stop it (Ctrl+C in its window), then run `play-pipeline update` "
            "again.")


def _move_exe_aside(exe: str) -> str | None:
    """Rename the running play-pipeline.exe to play-pipeline.exe.<pid>.old before pip
    runs; return the new name, or None if it could not be moved (pip then moves it
    itself). Windows lets a running .exe be renamed but not deleted, so when pip
    moved it into its own temp folder it could not delete it afterwards: every
    update printed "Failed to remove contents in a temporary directory", and a
    --user install, whose Scripts folder holds only this .exe, was left with a
    ~cripts folder (windows-latest, run 35997448389). With the .exe already gone,
    pip has nothing of it to move and writes a fresh one."""
    aside = f"{exe}.{os.getpid()}.old"
    try:
        os.rename(exe, aside)
    except OSError:
        return None
    return aside


def _remove_old_exes() -> None:
    """Delete the play-pipeline.exe.<pid>.old files earlier updates left. One whose
    process still runs cannot be deleted yet; it goes on a later start."""
    exe = _launcher_exe()
    if not exe:
        return
    folder, name = os.path.split(exe)
    try:
        leftovers = [f for f in os.listdir(folder) if f.startswith(name + ".") and f.endswith(".old")]
    except OSError:
        return
    for f in leftovers:
        try:
            os.remove(os.path.join(folder, f))
        except OSError:
            pass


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


def _run_installed(*args: str) -> subprocess.CompletedProcess:
    """This interpreter on the INSTALLED package, e.g. ("-m", "play_pipeline",
    "--version"). `-c` and `-m` put the working directory first on sys.path, and the
    user's folder can hold a play_pipeline checkout: macos-latest run 35991651633,
    pip installed 0.0.4 and update reported the checkout's 0.0.5. A new empty folder
    has nothing in it to stand in for the install."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="play-pipeline-check-") as empty:
        return subprocess.run([sys.executable, *args], cwd=empty, capture_output=True, text=True)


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
    exe = _launcher_exe() if _ON_WINDOWS else None
    if exe:
        refusal = _windows_lock_refusal(exe)
        if refusal:
            print(refusal, file=sys.stderr)
            return 2
    # Decided before pip runs: after a failed run removed the package there is no
    # install left to ask, and the reinstall line below must go to the same place.
    user = ["--user"] if _in_user_site() else []
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", *user, _REPO]
    print("$ " + " ".join(cmd), flush=True)
    aside = _move_exe_aside(exe) if exe else None
    rc = subprocess.call(cmd)
    if aside and not os.path.exists(exe):
        os.rename(aside, exe)          # pip wrote no new .exe: the command stays where it was
    if rc:
        print(f"update failed (pip exit {rc}); pip's ERROR line above says why. If pip could not "
              f"clone the repo, this machine needs GitHub access: `git ls-remote "
              f"{_REPO.removeprefix('git+')} HEAD` must print a commit hash.", file=sys.stderr)
        # pip does not roll back a removal that fails part-way: check the package survived.
        if _run_installed("-c", "import play_pipeline").returncode:
            print("The failed pip run removed the installed package. Reinstall it:\n"
                  f"  {_quoted(sys.executable)} -m pip install --force-reinstall --no-deps "
                  f"{''.join(u + ' ' for u in user)}\"{_REPO}\"",
                  file=sys.stderr)
        return rc
    new = _run_installed("-m", "play_pipeline", "--version").stdout.strip()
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

    # Before parse_args, which ends the process for --version: every start clears
    # what an earlier update left.
    if _ON_WINDOWS:
        _remove_old_exes()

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
