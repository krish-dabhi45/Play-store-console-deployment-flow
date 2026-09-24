"""Play deploy dashboard — a thin stdlib-HTTP layer over the deploy/ pipeline.

Routes (JSON unless noted):
  GET  /                      the form page (templates/index.html)
  GET  /static/<f>            app.js / app.css
  GET  /api/defaults          config defaults (LLM model, SA path) + an example input
  POST /api/validate          {input} -> {ok} | {findings:[{field,code,message}]}
  POST /api/deploy            {input, plan_only?, yes?} -> {run_id}
  GET  /api/runs/<id>         -> {status, exit_code?, log}
  POST /api/runs/<id>/stop    -> {stopped}
  GET  /api/settings          the .env as the Settings card shows it (secrets masked)
  POST /api/settings          {values:{KEY: value}} -> validated, then written to .env
  POST /api/settings/service-account  {json: "<key file text>"} -> checked with the
                              pipeline's own loader, stored in secrets/, .env pointed at it
  /api/settings reports `ready` / `setup_missing`: the dashboard's first-run setup asks
  for exactly those, and Deploy refuses to start until they are complete.

Every request must name this machine in Host (blocks DNS rebinding), and every POST
must be application/json from this page's own Origin (blocks another site's page
from posting here — a plain form or text/plain POST needs no CORS preflight).

Validate is the SAME validate_input the CLI runs, and Deploy runs the SAME
`python -m deploy run` (manufacture -> app -> plan -> deploy). Nothing here
reimplements pipeline logic; it validates, launches the run, and streams its output.
"""
from __future__ import annotations

import errno
import json
import os
import socket
import subprocess
import sys
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import play_pipeline
from play_pipeline import settings

from ..config import OUTPUT_DIR, load_config
from ..errors import InputBlocked
from ..input_validator import validate_input

PKG_DIR = Path(__file__).resolve().parent
CODE_ROOT = PKG_DIR.parents[1]                    # the directory that holds the deploy/ package
EXAMPLE = "focus-timer.no-aab.play.json"

_RUNS: dict[str, dict] = {}                       # run_id -> {proc, log, status, exit_code}
_LOCK = threading.Lock()


# --------------------------------------------------------------------- stages

def _env_path() -> str:
    return str(settings.env_path())                # read per request: Settings may change PLAY_ENV's file


def _example_input() -> dict:
    pkg = Path(play_pipeline.__file__).resolve().parent
    # The installed package carries it as play_pipeline/examples/; a checkout has it in examples/.
    for path in (pkg / "examples" / EXAMPLE, pkg.parent / "examples" / EXAMPLE):
        try:
            return json.loads(path.read_text())
        except OSError:
            continue
    return {}


def _child_env() -> dict[str, str]:
    env = {**os.environ,
           # unbuffered: stdout (plan ops) and stderr (stage banners) then arrive in
           # the order they were printed
           "PYTHONUNBUFFERED": "1"}
    # A source checkout (it has pyproject.toml) must be on the child's path for `-m
    # deploy` to import from any workspace. An installed copy imports on its own, and
    # putting site-packages on PYTHONPATH would rank it above the standard library.
    if (CODE_ROOT / "pyproject.toml").is_file():
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(CODE_ROOT), os.environ.get("PYTHONPATH")]))
    return env


def _spawn_deploy(run_id: str, input_path: Path, plan_only: bool, yes: bool) -> None:
    argv = [sys.executable, "-m", "deploy", "run", "--input", str(input_path)]
    if plan_only:
        argv.append("--plan-only")
    if yes:
        argv.append("--yes")
    # cwd = the workspace this dashboard runs in: the run reads the same .env and
    # writes the same output/ and run database the dashboard does.
    proc = subprocess.Popen(argv, cwd=os.getcwd(), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1, env=_child_env())
    with _LOCK:
        _RUNS[run_id] = {"proc": proc, "log": [f"$ {' '.join(argv[1:])}"],
                         "status": "running", "exit_code": None}

    def pump() -> None:
        for line in proc.stdout:                   # streamed line by line
            with _LOCK:
                _RUNS[run_id]["log"].append(line.rstrip("\n"))
        code = proc.wait()
        with _LOCK:
            r = _RUNS[run_id]
            r.update(status="done" if code == 0 else ("stopped" if r.get("stopped") else "failed"),
                     exit_code=code)

    threading.Thread(target=pump, daemon=True).start()


# --------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "PlayDashboard/1.0"

    def log_message(self, *_):                     # keep the console quiet
        pass

    # -- helpers
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _host_ok(self) -> bool:
        allowed = getattr(self.server, "allowed_hosts", None)
        if allowed is None:                        # bound to every interface on purpose
            return True
        return (self.headers.get("Host") or "").rsplit(":", 1)[0].lower() in allowed

    def _post_ok(self) -> str | None:
        """Why this POST is refused, or None."""
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return "POST must be application/json"
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.headers.get('Host')}":
            return f"cross-origin POST from {origin} refused"
        return None

    def _file(self, path: Path, ctype: str) -> None:
        try:
            self._send(200, path.read_bytes(), ctype)
        except OSError:
            self._json(404, {"error": f"{path.name} not found"})

    # -- routing
    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "unknown Host header"})
        p = self.path.split("?")[0]
        if p == "/":
            return self._file(PKG_DIR / "templates" / "index.html", "text/html; charset=utf-8")
        if p == "/static/app.js":
            return self._file(PKG_DIR / "static" / "app.js", "application/javascript")
        if p == "/static/app.css":
            return self._file(PKG_DIR / "static" / "app.css", "text/css")
        if p == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if p == "/api/defaults":
            return self._defaults()
        if p == "/api/settings":
            return self._json(200, settings.snapshot(settings.env_path()))
        if p.startswith("/api/runs/"):
            return self._run_status(p.rsplit("/", 1)[-1])
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "unknown Host header"})
        refused = self._post_ok()
        if refused:
            return self._json(403, {"error": refused})
        p = self.path.split("?")[0]
        try:
            if p == "/api/settings/service-account":
                text = self._body().get("json")
                if not isinstance(text, str) or not text.strip():
                    return self._json(400, {"error": 'body must be {"json": "<key file text>"}'})
                return self._json(200, settings.save_service_account(text, settings.env_path()))
            if p == "/api/settings":
                values = self._body().get("values")
                if not isinstance(values, dict):
                    return self._json(400, {"error": "body must be {\"values\": {KEY: value}}"})
                return self._json(200, settings.apply(values, settings.env_path()))
            if p == "/api/validate":
                return self._validate()
            if p == "/api/deploy":
                return self._deploy()
            if p.startswith("/api/runs/") and p.endswith("/stop"):
                return self._run_stop(p.split("/")[3])
        except Exception as e:                     # noqa: BLE001
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})
        self._json(404, {"error": "not found"})

    # -- endpoints
    def _defaults(self) -> None:
        try:
            cfg = load_config(_env_path())
            conf = {"nvidia_model": cfg.nvidia_model, "nvidia_base_url": cfg.nvidia_base_url,
                    "service_account_json": cfg.service_account_json,
                    "have_nvidia_key": bool(cfg.nvidia_api_key)}
        except Exception as e:                     # noqa: BLE001 — a bad .env must not 500 the page
            conf = {"config_error": f"{type(e).__name__}: {e}"}
        self._json(200, {"config": conf, "example": _example_input(),
                         "version": play_pipeline.__version__, "workspace": os.getcwd()})

    def _validate(self) -> None:
        raw = self._body().get("input", {})
        try:
            cfg = load_config(_env_path())
            validate_input(raw, cfg, full_run=True)
            self._json(200, {"ok": True})
        except InputBlocked as e:
            self._json(200, {"ok": False, "findings": [
                {"field": f.field, "code": f.code, "message": f.message} for f in e.findings]})

    def _deploy(self) -> None:
        body = self._body()
        raw = body.get("input", {})
        # Every run needs the four REQUIRED settings (manufacture: NVIDIA key + model;
        # app: developer id; plan/deploy: a loadable service-account key). Checked with
        # the values the run will actually read, before anything starts.
        env = settings.env_path()
        errors, _ = settings.check(settings.effective(env))
        missing = settings.setup_missing(env)
        if errors or missing:
            return self._json(200, {"ok": False, "setup_required": missing,
                                    "setup_errors": [{"key": k, "message": m} for k, m in errors]})
        try:
            cfg = load_config(_env_path())
            inp = validate_input(raw, cfg, full_run=True)
        except InputBlocked as e:
            return self._json(200, {"ok": False, "findings": [
                {"field": f.field, "code": f.code, "message": f.message} for f in e.findings]})
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        input_path = OUTPUT_DIR / f"{inp.app.package_name}-input.json"
        input_path.write_text(json.dumps(raw, indent=2))
        run_id = uuid.uuid4().hex[:12]
        _spawn_deploy(run_id, input_path, bool(body.get("plan_only")), bool(body.get("yes", True)))
        self._json(200, {"ok": True, "run_id": run_id})

    def _run_status(self, run_id: str) -> None:
        with _LOCK:
            run = _RUNS.get(run_id)
            if not run:
                return self._json(404, {"error": "no such run"})
            self._json(200, {"status": run["status"], "exit_code": run["exit_code"],
                             "log": list(run["log"])})

    def _run_stop(self, run_id: str) -> None:
        with _LOCK:
            run = _RUNS.get(run_id)
        if run and run["proc"].poll() is None:
            with _LOCK:
                run["stopped"] = True          # so the result reads "stopped by you", not a crash
            run["proc"].terminate()
            return self._json(200, {"stopped": True})
        self._json(200, {"stopped": False})


class DashboardServer(ThreadingHTTPServer):
    """ThreadingHTTPServer sets SO_REUSEADDR. On Windows that option lets a second
    process bind a port another socket is already listening on, so a second
    dashboard would start without an error and requests would reach either one.
    SO_EXCLUSIVEADDRUSE makes that bind fail (EADDRINUSE), as it does elsewhere."""
    if os.name == "nt":
        allow_reuse_address = False

        def server_bind(self) -> None:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()


def stop_command(port: int, os_name: str = os.name) -> str:
    """The shell command that stops whatever listens on `port`: PowerShell on
    Windows (no lsof or kill $(…) there), the lsof one elsewhere."""
    if os_name == "nt":
        return f"Stop-Process -Id (Get-NetTCPConnection -LocalPort {port} -State Listen).OwningProcess"
    return f"kill $(lsof -ti tcp:{port})"


def serve(host: str = "127.0.0.1", port: int = 8770, open_browser: bool = False) -> int:
    try:
        httpd = DashboardServer((host, port), Handler)
    except OSError as e:
        # Windows answers a bind against an exclusively held port (another
        # dashboard, see DashboardServer) with WSAEACCES rather than EADDRINUSE.
        if e.errno not in (errno.EADDRINUSE, getattr(errno, "WSAEACCES", errno.EADDRINUSE)):
            raise
        print(f"port {port} is already in use (another dashboard?). Stop it: "
              f"{stop_command(port)}  — or use another port: --port {port + 1}", file=sys.stderr)
        return 1
    port = httpd.server_address[1]                 # the real one when asked for port 0
    wildcard = host in ("0.0.0.0", "::", "")
    httpd.allowed_hosts = None if wildcard else {"127.0.0.1", "localhost", "[::1]", host.lower()}
    url = f"http://{'127.0.0.1' if wildcard else host}:{port}"
    print(f"Play deploy dashboard {play_pipeline.__version__} -> {url}  (Ctrl+C to stop)", flush=True)
    print(f"  workspace: {os.getcwd()}   .env: {settings.env_path().resolve()}", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        httpd.server_close()
    return 0


def main() -> None:
    raise SystemExit(serve(os.environ.get("PLAY_DASHBOARD_HOST", "127.0.0.1"),
                           int(os.environ.get("PLAY_DASHBOARD_PORT", "8770"))))


if __name__ == "__main__":
    main()
