"""Review jobs in SQLite, leased to one server at a time (ADR-0009, ADR-0073)."""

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
    tenant TEXT,
    lease_holder TEXT,
    lease_expires REAL,
    lease_gen INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_key ON jobs (caller, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
"""
FIELDS = ("record_id", "state", "caller", "request_id", "idempotency_key", "submitted_utc",
          "started_utc", "finished_utc", "error", "starts", "versions", "args", "rounds",
          "diff_sha256", "context_sha256", "tenant")
JSON_FIELDS = ("versions", "args", "rounds")
ADDED_COLUMNS = (("tenant", "TEXT"), ("lease_holder", "TEXT"), ("lease_expires", "REAL"),
                 ("lease_gen", "INTEGER NOT NULL DEFAULT 0"),
                 ("cancel_requested", "INTEGER NOT NULL DEFAULT 0"))
LEASE_FIELDS = ("lease_holder", "lease_expires", "lease_gen", "cancel_requested")


class JobStore:
    def __init__(self, records_dir: Path):
        self.path = Path(records_dir) / STORE_NAME
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
            for name, definition in ADDED_COLUMNS:
                if name not in columns:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")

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

    @staticmethod
    def _sets(fields: dict) -> tuple:
        return ([f"{k} = ?" for k in fields],
                [json.dumps(v) if k in JSON_FIELDS and v is not None else v
                 for k, v in fields.items()])

    def update(self, record_id: str, **fields) -> None:
        sets, values = self._sets(fields)
        with closing(self._connect()) as conn, conn:
            conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE record_id = ?",
                         values + [record_id])

    def claim(self, record_id: str, holder: str, expires: float, now: float,
              started_utc: str) -> Optional[dict]:
        """Lease the job to holder and count a start, in one UPDATE: only if it
        is queued, its lease has lapsed or holder already holds it; the claimed row,
        else None. Its
        lease_gen is the fencing token."""
        with closing(self._connect()) as conn, conn:
            taken = conn.execute(
                "UPDATE jobs SET state = 'running', lease_holder = ?, lease_expires = ?, "
                "lease_gen = lease_gen + 1, starts = starts + 1, started_utc = ? "
                "WHERE record_id = ? AND (state = 'queued' OR (state = 'running' AND "
                "(lease_expires IS NULL OR lease_expires <= ? OR lease_holder = ?)))",
                (holder, expires, started_utc, record_id, now, holder)).rowcount
            if taken != 1:
                return None
            return self._row(conn.execute("SELECT * FROM jobs WHERE record_id = ?",
                                          (record_id,)).fetchone())

    def write_held(self, record_id: str, holder: str, gen: int,
                   expires: Optional[float] = None, **fields) -> Optional[bool]:
        """Write fields, and move the lease's expiry if given, only while the
        job is running under this holder and token; None when refused, else
        whether a cancel was requested."""
        sets, values = self._sets(fields)
        if expires is not None:
            sets.append("lease_expires = ?")
            values.append(expires)
        with closing(self._connect()) as conn, conn:
            done = conn.execute(
                f"UPDATE jobs SET {', '.join(sets or ['lease_gen = lease_gen'])} "
                "WHERE record_id = ? AND state = 'running' AND lease_holder = ? "
                "AND lease_gen = ?", values + [record_id, holder, gen]).rowcount
            if done != 1:
                return None
            return bool(conn.execute("SELECT cancel_requested FROM jobs WHERE record_id = ?",
                                     (record_id,)).fetchone()[0])

    def cancel_queued(self, record_id: str, ended_utc: str) -> bool:
        """End a job nobody has claimed; False once someone has."""
        with closing(self._connect()) as conn, conn:
            return conn.execute(
                "UPDATE jobs SET state = 'canceled', finished_utc = ?, args = NULL, "
                "rounds = NULL WHERE record_id = ? AND state = 'queued'",
                (ended_utc, record_id)).rowcount == 1

    def request_cancel(self, record_id: str) -> None:
        """Ask a running job's holder to stop at its next round boundary."""
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE jobs SET cancel_requested = 1 "
                         "WHERE record_id = ? AND state = 'running'", (record_id,))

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
