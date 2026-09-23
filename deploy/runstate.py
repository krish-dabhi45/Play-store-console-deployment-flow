"""SQLite run-state store: idempotent re-entry + the error ledger (PRD §13).

The runs row keeps the open edit id (to resume the SAME edit after a crash) and
the exact deployed spec JSON (harden.py turns a halted run's spec into a
regression test).
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .errors import ErrorClass, LedgerEntry

_DDL = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  package TEXT NOT NULL,
  spec_hash TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  edit_id TEXT,              -- open edit to resume after a crash; NULL once abandoned/committed
  spec_json TEXT             -- the exact spec deployed; harden.py turns it into a regression test
);
CREATE TABLE IF NOT EXISTS phases (
  run_id TEXT NOT NULL,
  phase TEXT NOT NULL,
  done_at TEXT NOT NULL,
  PRIMARY KEY (run_id, phase)
);
CREATE TABLE IF NOT EXISTS image_shas (
  package TEXT NOT NULL,
  local_sha TEXT NOT NULL,   -- sha256 of the file on disk that we uploaded
  remote_sha TEXT NOT NULL,  -- the sha256 Google reported for the stored image
  seen_at TEXT NOT NULL,
  PRIMARY KEY (package, local_sha)
);
CREATE TABLE IF NOT EXISTS app_ids (
  package TEXT PRIMARY KEY,
  app_id TEXT NOT NULL,      -- the numeric Play Console id of the app this flow created
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  error_class TEXT NOT NULL,
  http_status INTEGER,
  field TEXT,
  google_reason TEXT,
  raw_detail TEXT,
  op_key TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def spec_hash(spec_json: str) -> str:
    return hashlib.sha256(spec_json.encode("utf-8")).hexdigest()


def make_run_id(package: str, spec_hash_: str, target_track: str) -> str:
    """Deterministic idempotency key (PRD §13) — a re-run of the same intent
    resumes the same run."""
    return hashlib.sha256(f"{package}:{spec_hash_}:{target_track}".encode("utf-8")).hexdigest()


class RunStateStore:
    def __init__(self, db_path: str):
        self._db_path = db_path
        with self._connect() as conn:
            conn.executescript(_DDL)

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def start_run(self, run_id: str, package: str, spec_hash_: str, spec_json: str) -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO runs (run_id, package, spec_hash, status, "
                "created_at, updated_at, spec_json) VALUES (?, ?, ?, 'running', ?, ?, ?)",
                (run_id, package, spec_hash_, now, now, spec_json),
            )

    def get_spec_json(self, run_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT spec_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return row["spec_json"] if row else None

    def get_edit(self, run_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT edit_id FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return row["edit_id"] if row else None

    def set_edit(self, run_id: str, edit_id: str | None) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE runs SET edit_id = ?, updated_at = ? WHERE run_id = ?",
                         (edit_id, _now(), run_id))

    def completed(self, run_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return bool(row) and row["status"] in ("committed", "noop")

    def result(self, run_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return row["status"] if row else None

    def mark(self, run_id: str, phase: str) -> None:
        with self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO phases (run_id, phase, done_at) VALUES (?, ?, ?)",
                         (run_id, phase, _now()))

    def done(self, run_id: str, phase: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM phases WHERE run_id = ? AND phase = ?",
                               (run_id, phase)).fetchone()
            return row is not None

    def clear_phases_except(self, run_id: str, keep) -> int:
        """Forget this run's phases apart from `keep`, returning how many went.

        Used when an edit is abandoned: every op staged inside it is gone from
        Google, so its "done" marker must go too or the next attempt skips work
        that was never applied."""
        keep = tuple(keep)
        with self._connect() as conn:
            if keep:
                holes = ",".join("?" * len(keep))
                cur = conn.execute(
                    f"DELETE FROM phases WHERE run_id = ? AND phase NOT IN ({holes})",
                    (run_id, *keep))
            else:
                cur = conn.execute("DELETE FROM phases WHERE run_id = ?", (run_id,))
            return cur.rowcount

    def record_image_sha(self, package: str, local_sha: str, remote_sha: str) -> None:
        """Remember that uploading the file with this local sha256 produced an
        image Google hashes as `remote_sha`.

        Google documents Image.sha256 only as "a sha256 hash of the image", never
        saying of which bytes, and Play re-encodes some uploads. Comparing the
        local file's hash to it therefore cannot be assumed correct — so the
        mapping is learned from the upload response instead of guessed. Where Play
        does store the bytes verbatim the two are equal and this changes nothing."""
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO image_shas (package, local_sha, remote_sha, "
                         "seen_at) VALUES (?, ?, ?, ?)", (package, local_sha, remote_sha, _now()))

    def known_image_shas(self, package: str) -> dict[str, str]:
        """local sha256 -> the sha256 Google reported, for everything uploaded so far."""
        with self._connect() as conn:
            rows = conn.execute("SELECT local_sha, remote_sha FROM image_shas WHERE package = ?",
                                (package,)).fetchall()
            return {r["local_sha"]: r["remote_sha"] for r in rows}

    def remember_app_id(self, package: str, app_id: str) -> None:
        """Keep the console id of an app this flow created, keyed by package.

        The console's App-content endpoints address an app by this numeric id and
        the androidpublisher API never exposes it, so it exists only at the moment
        the create returns. Kept here, a later run finds the app existing and pushes
        App content to it with no operator input; forgotten, the app the flow made
        is unreachable without hand-typing its id."""
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO app_ids (package, app_id, created_at) "
                         "VALUES (?, ?, ?)", (package, app_id, _now()))

    def app_id_for(self, package: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT app_id FROM app_ids WHERE package = ?",
                               (package,)).fetchone()
            return row["app_id"] if row else None

    def mark_status(self, run_id: str, status: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?",
                         (status, _now(), run_id))

    def add_ledger_entry(self, entry: LedgerEntry) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO ledger (run_id, ts, error_class, http_status, field, "
                "google_reason, raw_detail, op_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (entry.run_id, _now(), entry.error_class.value, entry.http_status, entry.field,
                 entry.google_reason, entry.raw_detail, entry.op_key),
            )
            return cur.lastrowid

    def ledger_for_run(self, run_id: str) -> list[LedgerEntry]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM ledger WHERE run_id = ? ORDER BY id",
                                (run_id,)).fetchall()
            return [
                LedgerEntry(run_id=r["run_id"], error_class=ErrorClass(r["error_class"]),
                            http_status=r["http_status"], field=r["field"],
                            google_reason=r["google_reason"], raw_detail=r["raw_detail"],
                            op_key=r["op_key"], id=r["id"], ts=r["ts"])
                for r in rows
            ]

    def status(self, run_id: str) -> dict:
        with self._connect() as conn:
            run = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            phases = conn.execute("SELECT phase, done_at FROM phases WHERE run_id = ? ORDER BY done_at",
                                  (run_id,)).fetchall()
            return {
                "run": dict(run) if run else None,
                "phases": [dict(p) for p in phases],
                "ledger": [e.__dict__ for e in self.ledger_for_run(run_id)],
            }
