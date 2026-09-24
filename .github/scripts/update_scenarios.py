"""Every way `play-pipeline update` is run, on a real machine (GitHub Actions
windows-latest / macos-latest). Nothing is faked: each scenario installs the
package, runs the real command against GitHub `main`, and checks the exit code,
the exact output and what is installed afterwards.

The updater under test is THIS commit's code: it is installed relabelled 0.0.0,
so `update` is a real upgrade to whatever `main` carries. Each scenario starts
from a clean interpreter (no play-pipeline anywhere) and says PASS or FAIL with
the reason; the script exits 1 if any failed.

    python .github/scripts/update_scenarios.py <checkout dir>
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import traceback
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # the Windows runner's console is cp1252
WIN = os.name == "nt"
PY = sys.executable
CHECKOUT = Path(sys.argv[1]).resolve()
TMP = Path(tempfile.mkdtemp(prefix="upd-"))
NEUTRAL = TMP / "neutral"                  # a folder with no play_pipeline in it
NEUTRAL.mkdir()
RESULTS: list[tuple[str, str]] = []


def sh(cmd, cwd=NEUTRAL, env=None, timeout=900, check=False) -> tuple[int, str]:
    """Run, merge stdout+stderr, echo it. communicate() reads to EOF, so on
    Windows this also waits for a handed-off update, which inherits the pipe."""
    shown = " ".join(str(c) for c in cmd)
    print(f"\n$ {shown}   (cwd {cwd})", flush=True)
    p = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, timeout=timeout,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       encoding="utf-8", errors="replace")
    out = p.stdout or ""
    print(out.rstrip(), flush=True)
    print(f"[exit {p.returncode}]", flush=True)
    if check and p.returncode:
        raise AssertionError(f"{shown} exited {p.returncode}")
    return p.returncode, out


def pip(*args, py=PY, **kw):
    return sh([py, "-m", "pip", *args, "--disable-pip-version-check"], **kw)


def script(scheme: str | None = None, py_scripts: Path | None = None) -> Path:
    folder = py_scripts or Path(sysconfig.get_path("scripts", scheme) if scheme else sysconfig.get_path("scripts"))
    return folder / ("play-pipeline.exe" if WIN else "play-pipeline")


def user_scheme() -> str:
    return "nt_user" if WIN else ("osx_framework_user" if sys.platform == "darwin" and
                                  sysconfig.get_config_var("PYTHONFRAMEWORK") else "posix_user")


def installed(py=PY) -> list[tuple[str, str]]:
    """Every play-pipeline this interpreter can see: (version, location)."""
    code = ("import importlib.metadata as m, json; print(json.dumps([(d.version, str(d._path)) "
            "for d in m.distributions(name='play-pipeline')]))")
    rc, out = sh([py, "-c", code])
    return [tuple(x) for x in json.loads(out.strip().splitlines()[-1])] if rc == 0 else []


def clean(py=PY) -> None:
    for _ in range(3):                      # system and --user copies
        if not installed(py):
            return
        pip("uninstall", "-y", "play-pipeline", py=py)
    assert not installed(py), f"could not remove play-pipeline: {installed(py)}"


def build_wheel(version: str) -> Path:
    src = TMP / f"src-{version}"
    shutil.copytree(CHECKOUT, src, ignore=shutil.ignore_patterns(".git", "build", "*.egg-info", "__pycache__"))
    init = src / "play_pipeline" / "__init__.py"
    init.write_text(re.sub(r'__version__ = ".*"', f'__version__ = "{version}"', init.read_text()))
    out = TMP / f"wheel-{version}"
    pip("wheel", "--no-deps", "-w", out, src, check=True)
    return next(out.glob("*.whl"))


def main_version() -> str:
    sh(["git", "-C", CHECKOUT, "fetch", "--depth", "1", "origin", "main"], check=True)
    rc, out = sh(["git", "-C", CHECKOUT, "show", "FETCH_HEAD:play_pipeline/__init__.py"], check=True)
    return re.search(r'__version__ = "(.+?)"', out).group(1)


def workspace() -> tuple[Path, dict[str, bytes]]:
    """A user's workspace: what update must never touch."""
    ws = Path(tempfile.mkdtemp(prefix="ws-", dir=TMP))
    files = {".env": b'PLAY_DEVELOPER_ID="123"\nNVIDIA_MODEL="m"\n',
             "secrets/play-service-account.json": b'{"client_email": "x@y.iam.gserviceaccount.com"}',
             "output/com.acme.app-1.json": b'{"package_name": "com.acme.app"}',
             "deploy_runs.db": b"SQLite format 3\x00fake"}
    for rel, data in files.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_bytes(data)
    return ws, files


def untouched(ws: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        assert (ws / rel).read_bytes() == data, f"update changed the workspace file {rel}"


def version_of(cmd: Path) -> str:
    rc, out = sh([cmd, "--version"])
    m = re.search(r"^play-pipeline (\S+)$", out, re.M)       # not the "not on PATH" hint before it
    assert rc == 0 and m, f"{cmd} --version failed (exit {rc})"
    return m.group(1)


def no_leftovers(cmd: Path, py=PY) -> None:
    """Windows: nothing an update leaves behind survives the next start: the renamed
    .exe (play-pipeline.exe.<pid>.old) is deleted then, and pip never had to move the
    running .exe into a temp folder it could not clean (~cripts for --user)."""
    if not WIN:
        return
    # A start of THIS commit's code deletes .old files no process runs. The install is
    # main's version after `update`, which may predate that cleanup, so the start
    # runs the checkout's code against the installed package's files.
    rc, _ = sh([py, "-m", "play_pipeline", "--version"], env={**os.environ, "PYTHONPATH": str(CHECKOUT)})
    assert rc == 0, "a start from the checkout failed"
    left = sorted(p.name for p in cmd.parent.glob(cmd.name + ".*.old"))
    assert left == [], f"left next to {cmd.name}: {left}"
    tilde = sorted(p.name for p in cmd.parent.parent.glob("~*"))
    assert tilde == [], f"pip left {tilde} in {cmd.parent.parent}"


def expect_upgraded(out: str, rc: int, cmd: Path, *, handed_off: bool, py=PY, old="0.0.0",
                    leftovers_checked=True) -> None:
    assert "WinError 32" not in out, "pip hit the locked play-pipeline.exe"
    if not handed_off:
        assert "Failed to remove contents in a temporary directory" not in out, \
            "pip moved the running .exe and could not clean it up"
    if handed_off:
        assert re.search(r"continues in .+ \(pid \d+\)", out), "no hand-off to python.exe"
    else:
        assert "continues in" not in out, "handed off where it should run pip itself"
    assert rc == 0, f"exit {rc}"
    assert f"was play-pipeline {old}, now play-pipeline {MAIN}" in out, f"no 'was {old}, now {MAIN}' line"
    have = installed(py)
    assert [v for v, _ in have] == [MAIN], f"installed afterwards: {have} (want exactly one {MAIN})"
    assert version_of(cmd) == MAIN, f"{cmd} does not report {MAIN}"
    if leftovers_checked:
        no_leftovers(cmd, py)


class Skip(Exception):
    """The scenario does not apply to this run; says why."""


def scenario(name):
    def wrap(fn):
        def run():
            print(f"\n{'=' * 78}\nSCENARIO {name}\n{'=' * 78}", flush=True)
            try:
                fn()
                RESULTS.append((name, "PASS"))
            except Skip as e:
                print(f"SKIP: {e}", flush=True)
                RESULTS.append((name, f"SKIP: {e}"))
            except Exception as e:                     # noqa: BLE001
                traceback.print_exc()
                RESULTS.append((name, f"FAIL: {e}"))
        return run
    return wrap


# ------------------------------------------------------------------ scenarios

@scenario("typed `play-pipeline update` from a workspace: upgrade, workspace untouched")
def typed_upgrade():
    clean()
    pip("install", OLD, check=True)
    ws, files = workspace()
    rc, out = sh([script(), "update"], cwd=ws)
    expect_upgraded(out, rc, script(), handed_off=False)
    untouched(ws, files)


@scenario("typed update again with nothing newer on main")
def same_version():
    clean()
    pip("install", OLD, check=True)
    sh([script(), "update"], check=True)               # now on main's version
    rc, out = sh([script(), "update"])
    assert rc == 0, f"exit {rc}"
    assert f"was play-pipeline {MAIN}, now play-pipeline {MAIN}" in out, "no 'was X, now X' line"
    assert "Same version as before" in out, "same version not reported"
    assert [v for v, _ in installed()] == [MAIN], f"installed afterwards: {installed()}"
    assert version_of(script()) == MAIN


@scenario("`python -m play_pipeline update` (no .exe involved)")
def via_python():
    clean()
    pip("install", OLD, check=True)
    ws, files = workspace()
    rc, out = sh([PY, "-m", "play_pipeline", "update"], cwd=ws)
    expect_upgraded(out, rc, script(), handed_off=False)
    untouched(ws, files)


@scenario("typed update from a folder that holds a play_pipeline checkout")
def from_checkout_folder():
    clean()
    pip("install", OLD, check=True)
    rc, out = sh([script(), "update"], cwd=CHECKOUT)
    assert "source checkout" not in out, "the update ran the checkout's code, not the install"
    expect_upgraded(out, rc, script(), handed_off=False)


@scenario("update while a dashboard of this version runs: goes through, the dashboard keeps running")
def dashboard_running():
    clean()
    pip("install", OLD, check=True)
    ws, _ = workspace()
    port = 8799
    dash = subprocess.Popen([str(script()), "--no-browser", "--port", str(port)], cwd=ws,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    api = f"http://127.0.0.1:{port}/api/defaults"
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(api, timeout=2).read()
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise AssertionError("dashboard did not come up")
        rc, out = sh([script(), "update"], cwd=ws)
        # the dashboard's launcher still runs the renamed .exe: it can go only once it stops
        expect_upgraded(out, rc, script(), handed_off=False, leftovers_checked=False)
        assert "Restart any running dashboard" in out
        running = json.loads(urllib.request.urlopen(api, timeout=5).read())["version"]
        assert running == "0.0.0", f"the running dashboard reports {running}, want its own 0.0.0"
    finally:
        dash.terminate()
        dash.wait(30)
    time.sleep(2)
    no_leftovers(script())


@scenario("another process holds play-pipeline.exe open (as 0.0.5-and-older dashboards did): nothing changes")
def exe_held_open():
    if not WIN:
        raise Skip("Windows only: macOS lets pip replace an open file")
    clean()
    pip("install", OLD, check=True)
    holder = subprocess.Popen([PY, "-c", "import sys, time; f = open(sys.argv[1], 'rb'); time.sleep(600)",
                               str(script())])
    try:
        time.sleep(2)
        rc, out = sh([script(), "update"])
        assert rc == 2 and "Nothing was changed" in out, f"exit {rc}"
        assert "WinError 32" not in out and "$ " not in out.split("Nothing was changed")[0], "pip ran"
        assert [v for v, _ in installed()] == ["0.0.0"], f"install changed: {installed()}"
        assert version_of(script()) == "0.0.0"
    finally:
        holder.kill()
        holder.wait(30)
    rc, out = sh([script(), "update"])                  # released: now it goes through
    expect_upgraded(out, rc, script(), handed_off=False)


@scenario("pip cannot clone the repo (no GitHub access): install left intact")
def pip_failure():
    clean()
    pip("install", OLD, check=True)
    empty_cfg = TMP / "empty.gitconfig"
    empty_cfg.write_text("")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(empty_cfg), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0",
           "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "", "SSH_ASKPASS": ""}
    rc, out = sh([script(), "update"], env=env)
    assert "update failed (pip exit" in out, "pip failure not reported"
    assert "removed the installed package" not in out, "reported the package removed"
    assert rc != 0, "a failed update exited 0"
    assert "continues in" not in out, "handed off"
    assert [v for v, _ in installed()] == ["0.0.0"], f"install changed: {installed()}"
    assert version_of(script()) == "0.0.0"


@scenario("editable install: refused, then --force replaces it")
def editable():
    clean()
    pip("install", "-e", CHECKOUT, check=True)
    rc, out = sh([script(), "update"])
    assert rc == 2 and "editable install" in out, f"exit {rc}"
    rc, out = sh([script(), "update", "--force"])
    assert rc == 0 and "WinError 32" not in out, f"exit {rc}"
    assert "continues in" not in out, "handed off"
    assert f"now play-pipeline {MAIN}" in out
    have = installed()
    assert [v for v, _ in have] == [MAIN], f"installed afterwards: {have}"
    assert version_of(script()) == MAIN


@scenario("running from a checkout without installing: refused")
def source_checkout():
    clean()
    rc, out = sh([PY, "-m", "play_pipeline", "update"], cwd=CHECKOUT)
    assert rc == 2 and "source checkout" in out, f"exit {rc}"


@scenario("installed in a venv")
def venv():
    clean()
    env_dir = TMP / "venv"
    sh([PY, "-m", "venv", env_dir], check=True)
    vpy = env_dir / ("Scripts/python.exe" if WIN else "bin/python")
    pip("install", OLD, py=vpy, check=True)
    vscript = script(py_scripts=env_dir / ("Scripts" if WIN else "bin"))
    rc, out = sh([vscript, "update"])
    expect_upgraded(out, rc, vscript, handed_off=False, py=vpy)
    assert installed() == [], "the venv update leaked into the base interpreter"


@scenario("installed with --user")
def user_install():
    clean()
    pip("install", "--user", OLD, check=True)
    uscript = script(user_scheme())
    assert uscript.exists(), f"--user install did not put the command at {uscript}"
    rc, out = sh([uscript, "update"])
    expect_upgraded(out, rc, uscript, handed_off=False)
    have = installed()
    usersite = os.path.normcase(sysconfig.get_path("purelib", user_scheme()))
    assert all(os.path.normcase(loc).startswith(usersite) for _, loc in have), \
        f"the update moved the install out of the user site: {have}"


def older_releases() -> list[str]:
    """Every release tag older than main's version, oldest first."""
    rc, out = sh(["git", "-C", CHECKOUT, "ls-remote", "--tags", "origin", "v*"], check=True)
    key = lambda v: tuple(int(x) for x in v.split("."))
    tags = set(re.findall(r"refs/tags/v(\d+\.\d+\.\d+)$", out, re.M))
    return sorted((v for v in tags if key(v) < key(MAIN)), key=key)


@scenario("every older release, installed from its tag, updates to main the way the docs say")
def older_releases_update():
    """GUIDE.md §7: on Windows, 0.0.3 and older update once with `py -m play_pipeline
    update` (their typed update ran pip from inside the running .exe); from 0.0.4
    on, the typed command. On macOS the typed command for every version."""
    releases = older_releases()
    if not releases:
        raise Skip(f"no release tag older than main's {MAIN}")
    failed = []
    for prev in releases:
        print(f"\n--- v{prev} -> {MAIN}", flush=True)
        try:
            clean()
            pip("install", f"git+https://github.com/krish-dabhi45/Play-store-console-deployment-flow.git@v{prev}",
                check=True)
            assert [v for v, _ in installed()] == [prev], f"installed {installed()}, want {prev}"
            ws, files = workspace()
            v = tuple(int(x) for x in prev.split("."))
            documented_py_m = WIN and v <= (0, 0, 3)
            cmd = [PY, "-m", "play_pipeline", "update"] if documented_py_m else [script(), "update"]
            rc, out = sh(cmd, cwd=ws)
            # 0.0.4 and 0.0.5 hand pip to python.exe on Windows (their own updater)
            expect_upgraded(out, rc, script(), handed_off=WIN and (0, 0, 4) <= v <= (0, 0, 5), old=prev)
            untouched(ws, files)
        except Exception as e:                      # noqa: BLE001 — try every release, then report
            traceback.print_exc()
            failed.append(f"v{prev}: {e}")
    assert not failed, "; ".join(failed)


if __name__ == "__main__":
    MAIN = main_version()
    OLD = build_wheel("0.0.0")
    print(f"\nmain carries {MAIN}; the updater under test is this commit, installed as 0.0.0 ({OLD.name})")
    for s in (typed_upgrade, same_version, via_python, from_checkout_folder, dashboard_running,
              exe_held_open, pip_failure, editable, source_checkout, venv, user_install, older_releases_update):
        s()
    clean()
    print(f"\n{'=' * 78}\nRESULTS ({'Windows' if WIN else sys.platform}, Python {sys.version.split()[0]})")
    for name, res in RESULTS:
        print(f"  {res.split(':')[0]:4}  {name}{'' if res == 'PASS' else '  -> ' + res[6:]}")
    sys.exit(0 if all(r == "PASS" or r.startswith("SKIP") for _, r in RESULTS) else 1)
