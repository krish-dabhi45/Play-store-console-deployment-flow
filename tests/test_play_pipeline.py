"""The installable command (play_pipeline) and the dashboard server it starts:
version, update's refusals, the package manifest, and the request guard."""
import http.client
import json
import os
import re
import socket
import sys
import threading
from pathlib import Path

import pytest

import play_pipeline
from play_pipeline import __main__ as cli, settings

ROOT = Path(__file__).parents[1]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in settings.keys():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("PLAY_ENV", raising=False)


# --------------------------------------------------------------------- CLI

def test_version(capsys):
    assert re.fullmatch(r"\d+\.\d+\.\d+", play_pipeline.__version__)
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0
    assert capsys.readouterr().out.strip() == f"play-pipeline {play_pipeline.__version__}"


@pytest.mark.parametrize("kind", ["editable", "source"])
def test_update_refuses_to_replace_a_checkout(monkeypatch, kind):
    monkeypatch.setattr(cli, "_install_kind", lambda: (kind, "file:///dev/checkout"))
    monkeypatch.setattr(cli.subprocess, "call", lambda *a, **k: pytest.fail("pip must not run"))
    assert cli.update(force=False) == 2


def test_update_installs_github_main_with_this_interpreter(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "_install_kind", lambda: ("installed", ""))
    monkeypatch.setattr(cli, "_in_user_site", lambda: False)
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "play-pipeline 9.9.9"})())
    assert cli.update(force=False) == 0
    assert calls == [[cli.sys.executable, "-m", "pip", "install", "--upgrade", cli._REPO]]
    assert "@" not in cli._REPO.split("github.com/")[1]       # no @ref: GitHub's default branch


class _Rec:
    """A RECORD entry: the path pip wrote, as importlib.metadata returns it."""
    def __init__(self, path):
        self.name, self._path = Path(path).name, path

    def locate(self):
        return self._path


@pytest.mark.parametrize("exe", ["play-pipeline", "play-pipeline.exe"])
def test_script_dir_names_the_folder_only_when_off_path(monkeypatch, tmp_path, exe):
    scripts = tmp_path / "Scripts"
    record = [_Rec(str(tmp_path / "play_pipeline" / "__main__.py")), _Rec(str(scripts / exe))]
    checkout = [_Rec(str(tmp_path / "play_pipeline" / "settings.py"))]   # egg-info: no script
    monkeypatch.setattr("importlib.metadata.distributions", lambda name: [
        type("D", (), {"files": checkout})(), type("D", (), {"files": record})()])
    monkeypatch.setenv("PATH", str(tmp_path / "elsewhere"))
    assert cli._script_dir() == str(scripts)
    assert str(scripts) in cli._path_hint(str(scripts))
    monkeypatch.setenv("PATH", str(scripts))
    assert cli._script_dir() is None


def test_path_hint_goes_to_stderr_and_keeps_version_on_stdout(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_script_dir", lambda: "/py/Scripts")
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    out, err = capsys.readouterr()
    assert out.strip() == f"play-pipeline {play_pipeline.__version__}"
    assert "/py/Scripts" in err and "not on PATH" in err


class _Dist:
    def __init__(self, files):
        self.files = files

    def read_text(self, name):
        return self.files.get(name)


@pytest.mark.parametrize("files,kind", [
    ({"INSTALLER": "pip\n"}, "installed"),
    ({"INSTALLER": "pip\n", "direct_url.json": '{"url": "file:///co", "dir_info": {"editable": true}}'}, "editable"),
    ({"PKG-INFO": "…"}, "source"),               # the egg-info a build leaves in a checkout
])
def test_install_kind(monkeypatch, files, kind):
    import importlib.metadata
    monkeypatch.setattr(importlib.metadata, "distribution", lambda name: _Dist(files))
    assert cli._install_kind()[0] == kind


# --------------------------------------------------------------------- package manifest

def test_every_package_on_disk_is_in_pyproject():
    tomllib = pytest.importorskip("tomllib")
    tool = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]
    on_disk = {".".join(p.parent.relative_to(ROOT).parts)
               for top in ("play_pipeline", "deploy", "playconsole")
               for p in (ROOT / top).rglob("__init__.py") if "__pycache__" not in p.parts}
    assert on_disk | {"play_pipeline.examples"} == set(tool["packages"])
    assert tool["package-dir"] == {"play_pipeline.examples": "examples"}


def test_package_data_covers_every_file_read_at_runtime():
    tomllib = pytest.importorskip("tomllib")
    tool = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]
    data = tool["package-data"]
    where = {"play_pipeline": ROOT / "play_pipeline", "play_pipeline.examples": ROOT / "examples",
             "deploy": ROOT / "deploy", "deploy.dashboard": ROOT / "deploy" / "dashboard"}
    shipped = {f.resolve() for pkg, globs in data.items() for g in globs for f in where[pkg].glob(g)}
    needed = [settings.TEMPLATE, ROOT / "examples" / "focus-timer.no-aab.play.json",
              ROOT / "deploy" / "resources" / "curse_words_en_us.txt",
              *[p for p in (ROOT / "deploy" / "dashboard" / "static").iterdir() if p.is_file()],
              *[p for p in (ROOT / "deploy" / "dashboard" / "templates").iterdir() if p.is_file()]]
    assert [str(n) for n in needed if n.resolve() not in shipped] == []


# --------------------------------------------------------------------- dashboard server

@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    from http.server import ThreadingHTTPServer
    from deploy.dashboard.server import Handler
    monkeypatch.chdir(tmp_path)                          # the workspace: .env lands here
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.allowed_hosts = {"127.0.0.1", "localhost", "[::1]"}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]

    def call(method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json",
             "Origin": f"http://127.0.0.1:{port}", **(headers or {})}
        c.request(method, path, None if body is None else json.dumps(body), h)
        r = c.getresponse()
        return r.status, json.loads(r.read() or b"{}")

    yield call, tmp_path
    httpd.shutdown()
    httpd.server_close()


def test_settings_api_reads_and_writes_the_workspace_env(dashboard):
    call, ws = dashboard
    status, snap = call("GET", "/api/settings")
    assert status == 200 and snap["exists"] is False and snap["sections"]
    status, res = call("POST", "/api/settings", {"values": {"PLAY_DEVELOPER_ID": "123"}})
    assert status == 200 and res["ok"] and res["changed"] == ["PLAY_DEVELOPER_ID"]
    assert "PLAY_DEVELOPER_ID=123" in (ws / ".env").read_text().splitlines()
    status, res = call("POST", "/api/settings", {"values": {"PLAY_MAX_RETRIES": "x"}})
    assert res["ok"] is False and res["errors"][0]["key"] == "PLAY_MAX_RETRIES"


@pytest.mark.parametrize("headers", [
    {"Content-Type": "text/plain"},              # a cross-site "simple" POST needs no preflight
    {"Origin": "http://evil.example"},
    {"Host": "evil.example:8770"},               # DNS rebinding
])
def test_foreign_requests_are_refused_before_anything_runs(dashboard, headers):
    call, ws = dashboard
    status, _ = call("POST", "/api/settings", {"values": {"PLAY_DEVELOPER_ID": "123"}}, headers)
    assert status == 403
    assert not (ws / ".env").exists()


def test_rebinding_host_cannot_read_settings(dashboard):
    call, _ = dashboard
    assert call("GET", "/api/settings", headers={"Host": "evil.example:8770"})[0] == 403


def test_defaults_carry_the_example_and_version(dashboard):
    call, ws = dashboard
    status, d = call("GET", "/api/defaults")
    assert status == 200 and d["example"]["app"]["package_name"]
    assert d["version"] == play_pipeline.__version__ and d["workspace"] == str(ws.resolve())


def test_busy_port_is_a_clear_message_not_a_traceback(capsys):
    from deploy.dashboard.server import serve
    from deploy.dashboard.server import stop_command
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert serve("127.0.0.1", port) == 1
    err = capsys.readouterr().err
    assert "already in use" in err and stop_command(port) in err


def test_the_stop_command_is_the_one_for_this_os():
    from deploy.dashboard.server import stop_command
    assert stop_command(8770, "posix") == "kill $(lsof -ti tcp:8770)"
    assert stop_command(8770, "nt") == \
        "Stop-Process -Id (Get-NetTCPConnection -LocalPort 8770 -State Listen).OwningProcess"


# --------------------------------------------------------------------- first-run setup

def test_launch_never_prompts_in_the_terminal(tmp_path, monkeypatch, capsys):
    """A fresh folder starts the dashboard, which asks for the settings itself."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.setup_wizard, "run", lambda *a, **k: pytest.fail("terminal setup must not run"))
    started = []
    import deploy.dashboard.server as server
    monkeypatch.setattr(server, "serve", lambda host, port, open_browser: started.append(port) or 0)
    assert cli.main(["--no-browser", "--port", "8799"]) == 0
    assert started == [8799]
    out = capsys.readouterr().out
    assert "Setup needed in" in out and "PLAY_DEVELOPER_ID" in out


def test_deploy_is_refused_until_setup_is_done(dashboard):
    call, ws = dashboard
    status, res = call("POST", "/api/deploy", {"input": {}, "plan_only": True})
    assert status == 200 and res["ok"] is False
    assert [m["key"] for m in res["setup_required"]] == list(settings.REQUIRED)


def test_key_upload_endpoint(dashboard):
    from tests.test_settings import sa_key_text
    call, ws = dashboard
    status, res = call("POST", "/api/settings/service-account", {"json": sa_key_text()})
    assert status == 200 and res["ok"] and (ws / "secrets" / "play-service-account.json").is_file()
    status, snap = call("GET", "/api/settings")
    assert "PLAY_SERVICE_ACCOUNT_JSON" not in [m["key"] for m in snap["setup_missing"]]
    assert call("POST", "/api/settings/service-account", {"json": "{}"})[1]["ok"] is False


# --------------------------------------------------------------------- update on Windows

@pytest.fixture
def windows_install(tmp_path, monkeypatch):
    """An installed copy on Windows with play-pipeline.exe at a known path; pip is a
    recorder, so nothing is installed for real."""
    exe = tmp_path / "Scripts" / "play-pipeline.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(cli, "_ON_WINDOWS", True)
    monkeypatch.setattr(cli, "_install_kind", lambda: ("installed", ""))
    monkeypatch.setattr(cli, "_launcher_exe", lambda: str(exe))
    monkeypatch.setattr(cli, "_delete_access_error", lambda path: 0)   # free unless _locked()
    monkeypatch.setattr(cli, "_in_user_site", lambda: False)
    pip_calls = []
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: pip_calls.append(cmd) or 0)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "play-pipeline 9.9.9", "returncode": 0})())
    return exe, pip_calls


def _locked(monkeypatch, exe):
    """What Windows answers while another process holds the .exe open: DELETE access
    refused with ERROR_SHARING_VIOLATION (32), measured on windows-latest."""
    def answer(path):
        assert path == str(exe)
        return 32
    monkeypatch.setattr(cli, "_delete_access_error", answer)


def test_typed_update_on_windows_runs_pip_itself_and_waits_for_it(windows_install, monkeypatch):
    """The command ends when the update does, with pip's exit code: this process no
    longer holds its own .exe (play_pipeline._drop_launcher_zip), so pip can move it."""
    exe, pip_calls = windows_install
    monkeypatch.setattr(cli.sys, "argv", [str(exe)[:-4], "update"])   # what pip's launcher leaves
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: pytest.fail("nothing is handed off"))
    assert cli.update(force=False) == 0
    assert pip_calls == [[cli.sys.executable, "-m", "pip", "install", "--upgrade", cli._REPO]]
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: 1)
    assert cli.update(force=False) == 1                                 # pip's failure is the exit code


def test_update_moves_its_own_exe_aside_before_pip_and_pip_writes_a_new_one(windows_install, monkeypatch):
    """windows-latest run 35997448389: pip moved the running .exe into its temp folder
    and could not delete it there ("Failed to remove contents in a temporary
    directory"; a --user install kept a ~cripts folder). The .exe is renamed next to
    itself first, so pip has nothing of it to move."""
    exe, _ = windows_install
    seen = []

    def pip(cmd):
        seen.append(exe.exists())
        exe.write_bytes(b"MZ-new")                      # pip installs the new launcher
        return 0
    monkeypatch.setattr(cli.subprocess, "call", pip)
    assert cli.update(force=False) == 0
    assert seen == [False]                              # gone before pip started
    assert exe.read_bytes() == b"MZ-new"
    assert [p.name for p in exe.parent.glob("*.old")] == [f"play-pipeline.exe.{os.getpid()}.old"]


def test_a_failed_pip_run_that_wrote_no_exe_puts_the_old_one_back(windows_install, monkeypatch):
    exe, _ = windows_install
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: 1)
    assert cli.update(force=False) == 1
    assert exe.read_bytes() == b"MZ" and not list(exe.parent.glob("*.old"))


def test_old_exes_are_removed_on_the_next_start(windows_install, monkeypatch):
    exe, _ = windows_install
    monkeypatch.setattr(cli, "_script_dir", lambda: None)
    left = exe.parent / "play-pipeline.exe.4242.old"
    left.write_bytes(b"MZ-old")
    other = exe.parent / "unrelated.old"
    other.write_bytes(b"x")
    with pytest.raises(SystemExit):
        cli.main(["--version"])                        # even a start that only prints the version
    assert not left.exists() and other.exists() and exe.exists()


def test_update_refuses_while_another_process_holds_the_exe(windows_install, monkeypatch, capsys):
    """A dashboard or run started by 0.0.5 or older keeps the .exe open; pip would
    remove the package and then fail on the .exe. Nothing may change."""
    exe, pip_calls = windows_install
    _locked(monkeypatch, exe)
    assert cli.update(force=False) == 2 and pip_calls == []
    err = capsys.readouterr().err
    assert "Nothing was changed" in err and "0.0.5 or older" in err


def test_in_use_only_for_a_sharing_violation(monkeypatch):
    """Access denied (5) is not "in use": saying a dashboard holds the file would be
    wrong, so it is left to pip to report."""
    for err, expected in ((32, True), (5, False), (0, False)):
        monkeypatch.setattr(cli, "_delete_access_error", lambda path, err=err: err)
        assert cli._in_use("x.exe") is expected


def test_a_failed_pip_run_names_its_own_error_and_checks_the_install(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_ON_WINDOWS", False)
    monkeypatch.setattr(cli, "_install_kind", lambda: ("installed", ""))
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: 1)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 1})())  # import fails
    assert cli.update(force=False) == 1
    err = capsys.readouterr().err
    assert "pip's ERROR line above" in err and "The repo is private" not in err
    assert "removed the installed package" in err and "--force-reinstall --no-deps" in err


# --------------------------------------------------------------------- dashboard form defaults

def test_every_dashboard_checkbox_starts_at_the_spec_default():
    """fillForm gives a key the input leaves out the box's `checked` attribute. That
    attribute must be the spec default: an input without app_content (the kerf
    example) unticked "Content rating: all No", so the rating was never sent."""
    from deploy.spec import PlayInput
    html = (ROOT / "deploy" / "dashboard" / "templates" / "index.html").read_text()
    boxes = re.findall(r'<input type="checkbox" data-field="([\w.]+)"([^>]*)>', html)
    assert boxes
    for df, attrs in boxes:
        section, key = df.split(".")
        default = PlayInput.model_fields[section].annotation.model_fields[key].default
        assert ("checked" in attrs) is default, df


def test_the_form_carries_every_app_content_answer():
    """buildInput rebuilt app_content from the form alone, so an answer with no
    control (uses_advertising_id) was dropped and the Advertising ID was never sent."""
    from deploy.spec import InputAppContent
    html = (ROOT / "deploy" / "dashboard" / "templates" / "index.html").read_text()
    controls = set(re.findall(r'data-field="app_content\.(\w+)"', html))
    assert set(InputAppContent.model_fields) == controls
    for key in ("contains_ads", "uses_advertising_id"):         # "" = not answered, never a guess
        select = re.search(rf'<select data-field="app_content.{key}">(.*?)</select>', html).group(1)
        assert re.findall(r'value="(\w*)"', select) == ["", "false", "true"], key


def test_the_dashboard_shows_and_sends_the_recorded_data_types():
    """data_safety.collected rode along unseen from an imported input: an entry marked
    collected kept Data safety from being answered "No", and the form had no control
    to see or clear it (Quill Notes, Purchase history)."""
    html = (ROOT / "deploy" / "dashboard" / "templates" / "index.html").read_text()
    js = (ROOT / "deploy" / "dashboard" / "static" / "app.js").read_text()
    assert 'data-field="data_safety.collected"' in html and 'id="ds-collected"' in html
    assert re.search(r'collected: box\(i, "collected"\), shared: box\(i, "shared"\)', js)


def test_a_second_dashboard_on_the_same_port_is_refused(capsys):
    """Two real dashboards: the second must get the message, never share the port
    (Windows SO_REUSEADDR allowed exactly that) and never a traceback."""
    from deploy.dashboard.server import DashboardServer, Handler, serve
    first = DashboardServer(("127.0.0.1", 0), Handler)
    try:
        assert serve("127.0.0.1", first.server_address[1]) == 1
    finally:
        first.server_close()
    assert "already in use" in capsys.readouterr().err


def test_a_user_install_is_upgraded_in_the_user_site(monkeypatch):
    """macos-latest, run 35986963780: without --user, pip moved a --user install into
    the interpreter's site-packages and deleted ~/Library/Python/3.14/bin/play-pipeline."""
    calls = []
    monkeypatch.setattr(cli, "_ON_WINDOWS", False)
    monkeypatch.setattr(cli, "_install_kind", lambda: ("installed", ""))
    monkeypatch.setattr(cli, "_in_user_site", lambda: True)
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "play-pipeline 9.9.9"})())
    assert cli.update(force=False) == 0
    assert calls == [[cli.sys.executable, "-m", "pip", "install", "--upgrade", "--user", cli._REPO]]


def test_in_user_site_reads_where_the_running_install_lives(monkeypatch, tmp_path):
    import site
    from importlib import metadata
    user = tmp_path / "user-site"
    dist = type("D", (), {"locate_file": lambda self, p: user})()
    monkeypatch.setattr(metadata, "distribution", lambda name: dist)
    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(site, "getusersitepackages", lambda: str(user))
    assert cli._in_user_site() is True
    monkeypatch.setattr(site, "getusersitepackages", lambda: str(tmp_path / "other"))
    assert cli._in_user_site() is False
    monkeypatch.setattr(site, "ENABLE_USER_SITE", False)              # a venv
    monkeypatch.setattr(site, "getusersitepackages", lambda: str(user))
    assert cli._in_user_site() is False


def test_the_reinstall_line_after_a_failed_run_keeps_a_user_install_in_the_user_site(monkeypatch, capsys):
    """Asked before pip runs: after the failed run removed the package, nothing is left
    to ask, and a reinstall without --user would land outside the user site."""
    asked = []
    monkeypatch.setattr(cli, "_ON_WINDOWS", False)
    monkeypatch.setattr(cli, "_install_kind", lambda: ("installed", ""))
    monkeypatch.setattr(cli, "_in_user_site", lambda: asked.append(1) or True)
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: 1)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 1})())
    assert cli.update(force=False) == 1
    assert asked == [1]
    assert f'--force-reinstall --no-deps --user "{cli._REPO}"' in capsys.readouterr().err


def test_the_after_checks_ask_the_install_not_a_checkout_in_the_users_folder(monkeypatch, tmp_path, capsys):
    """macos-latest run 35991651633: run from a folder holding a play_pipeline
    checkout, `-m play_pipeline --version` read the checkout (0.0.5) while pip had
    installed 0.0.4. The version check and the survived-install check run from an
    empty folder."""
    (tmp_path / "play_pipeline").mkdir()
    (tmp_path / "play_pipeline" / "__init__.py").write_text('__version__ = "9.9.9"')
    monkeypatch.chdir(tmp_path)
    seen = []

    def run(cmd, cwd=None, **kw):
        seen.append((cmd[1:], cwd, sorted(os.listdir(cwd)) if cwd else None))
        return type("R", (), {"stdout": "play-pipeline 1.2.3", "returncode": 0})()
    monkeypatch.setattr(cli, "_ON_WINDOWS", False)
    monkeypatch.setattr(cli, "_install_kind", lambda: ("installed", ""))
    monkeypatch.setattr(cli, "_in_user_site", lambda: False)
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: 0)
    monkeypatch.setattr(cli.subprocess, "run", run)
    assert cli.update(force=False) == 0
    assert seen == [(["-m", "play_pipeline", "--version"], seen[0][1], [])]
    assert Path(seen[0][1]).resolve() != tmp_path.resolve()
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: 1)             # the failed-run check too
    seen.clear()
    cli.update(force=False)
    assert seen[0][0] == ["-c", "import play_pipeline"] and seen[0][2] == []


def test_a_run_from_the_launcher_does_not_keep_the_exe_open(tmp_path):
    """pip's Windows launcher runs `python play-pipeline.exe` (the .exe is a zip holding
    __main__.py, first on sys.path). importlib.metadata kept every zip on sys.path
    open for the life of the process, and that handle made Windows refuse to move the
    .exe (WinError 32; windows-latest run 35996424001). Run the same way here: after
    our metadata lookups and pydantic models, the .exe is off sys.path and no ZipFile
    holds it."""
    import subprocess, textwrap, zipfile
    exe = tmp_path / "play-pipeline.exe"
    with zipfile.ZipFile(exe, "w") as z:
        z.writestr("__main__.py", textwrap.dedent("""
            import gc, json, os, sys, zipfile
            import importlib.metadata as md
            from play_pipeline.__main__ import main      # what pip's launcher script imports
            list(md.distributions())                     # our lookups; pydantic's plugin scan
            import deploy.spec                           # builds pydantic models
            here = os.path.normcase(sys.argv[0])
            held = [o.filename for o in gc.get_objects()
                    if isinstance(o, zipfile.ZipFile) and o.fp and os.path.normcase(o.filename or "") == here]
            print(json.dumps({"on_path": any(os.path.normcase(str(p)) == here for p in sys.path),
                              "held": held}))
        """))
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    out = subprocess.run([sys.executable, str(exe)], env=env, cwd=tmp_path,
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.splitlines()[-1]) == {"on_path": False, "held": []}
