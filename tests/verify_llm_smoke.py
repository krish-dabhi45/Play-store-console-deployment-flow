"""End-to-end smoke test of `python -m deploy manufacture` over a REAL socket.

A local HTTP server speaks the NVIDIA NIM wire format (OpenAI-compatible SSE) and
the real CLI is run against it with NVIDIA_BASE_URL pointing at it. Everything on
this side is real: config from the environment, build_llm_client, httpx over TCP,
the streamed response, the parse/validate/repair loop, spec assembly, the local
validation gate, and the written spec.json. Only NVIDIA itself is substituted, so
no API key and no quota are needed.

    python tests/verify_llm_smoke.py     # prints VERIFIED ... or raises

The server deliberately answers the first request with copy that breaks two rules
(a promo term and a banned filler word) and the second with clean copy, so the
repair loop must feed the exact violations back and then accept.
"""
from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.deploy.test_manufacture import DESCRIPTION, GOOD  # noqa: E402

EXAMPLE = ROOT / "examples" / "relay-habit-tracker.play.json"
BAD = {**GOOD,
       "title": "Best Relay Habit Tracker",                      # Play promo term
       "shortDescription": "A seamless way to keep streaks through skips and misses."}
ANSWERS = [BAD, GOOD]


class Nim(http.server.BaseHTTPRequestHandler):
    """Minimal NIM: checks the request the client sends, then streams the answer
    back in small SSE chunks (plus a reasoning chunk the client must drop)."""

    requests: list[dict] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Nim.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                             "body": body})
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        answer = json.dumps(ANSWERS[min(len(Nim.requests) - 1, len(ANSWERS) - 1)])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def chunk(delta: dict, finish=None):
            payload = {"choices": [{"delta": delta, **({"finish_reason": finish} if finish else {})}]}
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()

        chunk({"reasoning_content": "weighing the character budget..."})
        for i in range(0, len(answer), 37):
            chunk({"content": answer[i:i + 37]})
        chunk({}, finish="stop")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, *a):
        pass


def main() -> None:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Nim)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    tmp = Path(tempfile.mkdtemp(prefix="llm-smoke-"))
    (tmp / "app-release.aab").write_bytes(b"not a real bundle")
    raw = json.loads(EXAMPLE.read_text())
    raw["release"]["aab_path"] = str(tmp / "app-release.aab")
    inp = tmp / "input.json"
    inp.write_text(json.dumps(raw))
    out = tmp / "spec.json"

    env = {**os.environ,
           "NVIDIA_API_KEY": "smoke-key",
           "NVIDIA_BASE_URL": f"http://127.0.0.1:{port}/v1",
           "NVIDIA_MODEL": "smoke/model-v1",
           "LLM_MAX_ATTEMPTS": "3",
           "LLM_MAX_TOKENS": "4096",
           "PLAY_DB_PATH": str(tmp / "runs.db")}
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "deploy", "--env", str(tmp / "no.env"),
             "manufacture", "--input", str(inp), "--out", str(out)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    finally:
        httpd.shutdown()

    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
    assert proc.stdout.strip() == str(out), proc.stdout

    # the wire: what the client actually sent to "NVIDIA"
    assert len(Nim.requests) == 2, f"expected a repair round trip, got {len(Nim.requests)}"
    first, second = Nim.requests
    assert first["auth"] == "Bearer smoke-key"
    assert first["body"]["model"] == "smoke/model-v1"
    assert first["body"]["stream"] is True and first["body"]["max_tokens"] == 4096
    assert first["body"]["messages"][0]["role"] == "system"
    feedback = second["body"]["messages"][1]["content"]
    for expected in ("listing.title", "'Best'", "seamless"):
        assert expected in feedback, f"{expected!r} missing from the repair feedback:\n{feedback}"

    # the result: prose from the model, facts from the input file
    spec = json.loads(out.read_text())
    listing = spec["listings"]["en-US"]
    assert listing["title"] == GOOD["title"], listing["title"]
    assert listing["full_description"] == DESCRIPTION           # newlines survived the stream
    assert spec["package_name"] == raw["app"]["package_name"]
    assert spec["details"]["contact_email"] == raw["contact"]["email"]
    assert spec["track"]["track"] == raw["release"]["track"]
    assert spec["data_safety"]["safety_labels_csv"].splitlines()[0] == (
        "data_type,collected,shared,purpose,optional")

    print(f"VERIFIED: real CLI over 127.0.0.1:{port} — 2 requests (1 repair round trip), "
          f"streamed answer reassembled, reasoning dropped, spec written to {out.name} "
          f"({len(out.read_text())} bytes)")


if __name__ == "__main__":
    main()
