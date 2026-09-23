"""Play deploy dashboard — a thin stdlib-HTTP layer over the deploy/ pipeline.

Routes (JSON unless noted):
  GET  /                      the form page (templates/index.html)
  GET  /static/<f>            app.js / app.css
  GET  /api/defaults          config defaults (LLM model, SA path) + an example input
  POST /api/validate          {input} -> {ok} | {findings:[{field,code,message}]}
  POST /api/deploy            {input, plan_only?, yes?} -> {run_id}
  GET  /api/runs/<id>         -> {status, exit_code?, log}
  POST /api/runs/<id>/stop    -> {stopped}

Validate is the SAME validate_input the CLI runs, and Deploy runs the SAME
`python -m deploy run` (manufacture -> app -> plan -> deploy). Nothing here
reimplements pipeline logic; it validates, launches the run, and streams its output.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..config import OUTPUT_DIR, load_config
from ..errors import InputBlocked
from ..input_validator import validate_input

PKG_DIR = Path(__file__).resolve().parent
REPO_DIR = PKG_DIR.parents[1]                     # the Play-store-...-flow checkout root
ENV_PATH = os.environ.get("PLAY_ENV", ".env")

_RUNS: dict[str, dict] = {}                       # run_id -> {proc, log, status, exit_code}
_LOCK = threading.Lock()


# --------------------------------------------------------------------- stages

def _example_input() -> dict:
    ex = REPO_DIR / "examples" / "focus-timer.no-aab.play.json"
    try:
        return json.loads(ex.read_text())
    except OSError:
        return {}


def _spawn_deploy(run_id: str, input_path: Path, plan_only: bool, yes: bool) -> None:
    argv = [sys.executable, "-m", "deploy", "run", "--input", str(input_path)]
    if plan_only:
        argv.append("--plan-only")
    if yes:
        argv.append("--yes")
    proc = subprocess.Popen(argv, cwd=str(REPO_DIR), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1,
                            env={**os.environ, "PYTHONPATH": str(REPO_DIR),
                                 # unbuffered: stdout (plan ops) and stderr (stage banners)
                                 # then arrive in the order they were printed
                                 "PYTHONUNBUFFERED": "1"})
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

    def _file(self, path: Path, ctype: str) -> None:
        try:
            self._send(200, path.read_bytes(), ctype)
        except OSError:
            self._json(404, {"error": f"{path.name} not found"})

    # -- routing
    def do_GET(self) -> None:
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
        if p.startswith("/api/runs/"):
            return self._run_status(p.rsplit("/", 1)[-1])
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        p = self.path.split("?")[0]
        try:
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
            cfg = load_config(ENV_PATH)
            conf = {"nvidia_model": cfg.nvidia_model, "nvidia_base_url": cfg.nvidia_base_url,
                    "service_account_json": cfg.service_account_json,
                    "have_nvidia_key": bool(cfg.nvidia_api_key)}
        except Exception as e:                     # noqa: BLE001 — a bad .env must not 500 the page
            conf = {"config_error": f"{type(e).__name__}: {e}"}
        self._json(200, {"config": conf, "example": _example_input()})

    def _validate(self) -> None:
        raw = self._body().get("input", {})
        try:
            cfg = load_config(ENV_PATH)
            validate_input(raw, cfg)
            self._json(200, {"ok": True})
        except InputBlocked as e:
            self._json(200, {"ok": False, "findings": [
                {"field": f.field, "code": f.code, "message": f.message} for f in e.findings]})

    def _deploy(self) -> None:
        body = self._body()
        raw = body.get("input", {})
        try:
            cfg = load_config(ENV_PATH)
            inp = validate_input(raw, cfg)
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


def main() -> None:
    host = os.environ.get("PLAY_DASHBOARD_HOST", "127.0.0.1")
    port = int(os.environ.get("PLAY_DASHBOARD_PORT", "8770"))
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"Play deploy dashboard -> http://{host}:{port}  (Ctrl+C to stop)", flush=True)
    print(f"  pipeline: {REPO_DIR}   env: {ENV_PATH}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
        httpd.shutdown()


if __name__ == "__main__":
    main()
