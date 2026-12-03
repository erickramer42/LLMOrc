"""Review jobs in SQLite beside the records, so a restart resumes them (ADR-0009)."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import List, Optional

STORE_NAME = "jobs.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    record_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    caller TEXT NOT NULL,
    request_id TEXT,
    idempotency_key TEXT,
    submitted_utc TEXT NOT NULL,
    started_utc TEXT,
    finished_utc TEXT,
    error TEXT,
    starts INTEGER NOT NULL DEFAULT 0,
    versions TEXT,
    args TEXT,
    rounds TEXT,
    diff_sha256 TEXT,
    context_sha256 TEXT,
    tenant TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_key ON jobs (caller, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
"""
FIELDS = ("record_id", "state", "caller", "request_id", "idempotency_key", "submitted_utc",
          "started_utc", "finished_utc", "error", "starts", "versions", "args", "rounds",
          "diff_sha256", "context_sha256", "tenant")
JSON_FIELDS = ("versions", "args", "rounds")


class JobStore:
    def __init__(self, records_dir: Path):
        self.path = Path(records_dir) / STORE_NAME
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
            if "tenant" not in columns:
                conn.execute("ALTER TABLE jobs ADD COLUMN tenant TEXT")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _row(row: Optional[sqlite3.Row]) -> Optional[dict]:
        if row is None:
            return None
        job = dict(row)
        for key in JSON_FIELDS:
            job[key] = json.loads(job[key]) if job[key] is not None else None
        return job

    def insert(self, job: dict) -> None:
        """sqlite3.IntegrityError when the caller's idempotency key is taken."""
        values = [json.dumps(job.get(k)) if k in JSON_FIELDS and job.get(k) is not None
                  else job.get(k, 0 if k == "starts" else None) for k in FIELDS]
        with closing(self._connect()) as conn, conn:
            conn.execute(f"INSERT INTO jobs ({', '.join(FIELDS)}) "
                         f"VALUES ({', '.join('?' for _ in FIELDS)})", values)

    def update(self, record_id: str, **fields) -> None:
        sets = [f"{k} = ?" for k in fields]
        values = [json.dumps(v) if k in JSON_FIELDS and v is not None else v
                  for k, v in fields.items()]
        with closing(self._connect()) as conn, conn:
            conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE record_id = ?",
                         values + [record_id])

    def get(self, record_id: str) -> Optional[dict]:
        with closing(self._connect()) as conn:
            return self._row(conn.execute("SELECT * FROM jobs WHERE record_id = ?",
                                          (record_id,)).fetchone())

    def by_key(self, caller: str, key: str) -> Optional[dict]:
        with closing(self._connect()) as conn:
            return self._row(conn.execute(
                "SELECT * FROM jobs WHERE caller = ? AND idempotency_key = ?",
                (caller, key)).fetchone())

    def in_states(self, *states: str) -> List[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE state IN ({', '.join('?' for _ in states)}) "
                "ORDER BY submitted_utc", states).fetchall()
        return [self._row(r) for r in rows]
