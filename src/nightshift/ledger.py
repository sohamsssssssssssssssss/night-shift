"""Transactional trial records. Callers own and close the returned connection."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
BEGIN;
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    repo TEXT NOT NULL,
    test_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'queued', 'running', 'verified', 'rejected', 'unproven', 'needs_human'
    )),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    kind TEXT NOT NULL,
    passed INTEGER NOT NULL CHECK (passed >= 0),
    failed INTEGER NOT NULL CHECK (failed >= 0),
    total INTEGER NOT NULL CHECK (total = passed + failed),
    outcome TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    ts TEXT NOT NULL,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
COMMIT;
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_ledger_path(path: str | Path) -> str:
    """Accept SQLite's in-memory sentinel or a plain on-disk ledger path."""
    raw = str(path)
    if raw == ":memory:":
        return raw
    if raw.startswith("file:") or "?" in raw or "\x00" in raw:
        raise ValueError("expected a plain ledger path, not a SQLite URI or invalid filename")
    try:
        resolved = Path(path).expanduser().resolve()
        if resolved.suffix != ".sqlite3" or not resolved.parent.is_dir():
            raise ValueError("expected a .sqlite3 path with an existing parent directory")
    except (OSError, RuntimeError) as exc:
        raise ValueError("cannot resolve ledger path") from exc
    return str(resolved)


def open_ledger(path: str | Path) -> sqlite3.Connection:
    safe = resolve_ledger_path(path)
    db = sqlite3.connect(safe, isolation_level="IMMEDIATE", uri=False)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        with db:
            db.executescript(_SCHEMA)
    except sqlite3.Error:
        db.close()
        raise
    return db


def _event(db: sqlite3.Connection, job_id: int, name: str, **data: str | int) -> None:
    db.execute(
        "INSERT INTO events (job_id, ts, type, payload_json) VALUES (?, ?, ?, ?)",
        (job_id, _now(), name, json.dumps(data)),
    )


def create_job(db: sqlite3.Connection, repo: str, test_id: str) -> int:
    now = _now()
    with db:
        cursor = db.execute(
            """INSERT INTO jobs (repo, test_id, status, created_at, updated_at)
               VALUES (?, ?, 'queued', ?, ?)""",
            (repo, test_id, now, now),
        )
        job_id = cursor.lastrowid
        assert job_id is not None
        _event(db, job_id, "job_created", status="queued")
        return job_id


def record_attempt(
    db: sqlite3.Connection,
    job_id: int,
    kind: str,
    passed: int,
    failed: int,
    outcome: str,
    idempotency_key: str,
    *,
    started_at: str | None = None,
    failure_tail: str = "",
    finished_at: str | None = None,
) -> sqlite3.Row:
    """Store a completed trial once, returning the first result on replay."""
    end = finished_at or _now()
    with db:
        cursor = db.execute(
            """INSERT INTO attempts
               (job_id, kind, passed, failed, total, outcome, started_at, finished_at,
                idempotency_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(idempotency_key) DO NOTHING""",
            (job_id, kind, passed, failed, passed + failed, outcome,
             started_at or end, end, idempotency_key),
        )
        row = db.execute(
            "SELECT * FROM attempts WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        if cursor.rowcount:
            _event(db, job_id, "attempt_recorded", attempt_id=row["id"])
            if kind == "baseline" and outcome == "failed":
                _event(db, job_id, "baseline_failure", tail=failure_tail[-2000:])
        return row


def set_status(db: sqlite3.Connection, job_id: int, status: str) -> None:
    """Advance a pending job. Repeating the current status is a no-op."""
    with db:
        cursor = db.execute(
            """UPDATE jobs SET status = ?, updated_at = ?
               WHERE id = ? AND status IN ('queued', 'running')
               AND status != ? AND ? != 'queued'""",
            (status, _now(), job_id, status, status),
        )
        if cursor.rowcount:
            _event(db, job_id, "status_changed", status=status)
            return
        row = db.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        if row["status"] != status:
            raise ValueError(f"Cannot transition from {row['status']} to {status}")


def list_jobs(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM jobs ORDER BY id").fetchall()


def resume_pending(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute(
        "SELECT * FROM jobs WHERE status IN ('queued', 'running') ORDER BY id"
    ).fetchall()
