import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from nightshift.ledger import (
    create_job,
    list_jobs,
    open_ledger,
    record_attempt,
    resume_pending,
    set_status,
)


def test_replayed_attempt_returns_original(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite3"
    with closing(open_ledger(path)) as db:
        job = create_job(db, "repo", "test_clock")
        first = record_attempt(db, job, "probe", 9, 1, "flaky", "probe-1")
        assert first["total"] == 10
    with closing(open_ledger(path)) as db:
        replay = record_attempt(db, job, "probe", 10, 0, "clean", "probe-1")
        assert replay == first
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
        events = db.execute("SELECT type FROM events ORDER BY id").fetchall()
        assert [row[0] for row in events] == ["job_created", "attempt_recorded"]


def test_resume_after_reopening(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite3"
    with closing(open_ledger(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        queued = create_job(db, "repo", "test_a")
        running = create_job(db, "repo", "test_b")
        set_status(db, running, "running")
        done = create_job(db, "repo", "test_c")
        set_status(db, done, "verified")
    with closing(open_ledger(path)) as db:
        assert [row["id"] for row in resume_pending(db)] == [queued, running]
        assert [row["status"] for row in list_jobs(db)] == ["queued", "running", "verified"]


@pytest.mark.parametrize("terminal", ["verified", "rejected", "unproven", "needs_human"])
def test_terminal_status_is_final(tmp_path: Path, terminal: str) -> None:
    with closing(open_ledger(tmp_path / "ledger.sqlite3")) as db:
        job = create_job(db, "repo", "test_clock")
        set_status(db, job, "running")
        set_status(db, job, terminal)
        set_status(db, job, terminal)
        with pytest.raises(ValueError):
            set_status(db, job, "running")
        assert list_jobs(db)[0]["status"] == terminal
        assert not resume_pending(db)


def test_invalid_writes_leave_ledger_unchanged(tmp_path: Path) -> None:
    with closing(open_ledger(tmp_path / "ledger.sqlite3")) as db:
        job = create_job(db, "repo", "test_clock")
        with pytest.raises(sqlite3.IntegrityError):
            set_status(db, job, "unknown")
        with pytest.raises(sqlite3.IntegrityError):
            record_attempt(db, job + 1, "probe", 1, 0, "clean", "missing")
        assert list_jobs(db)[0]["status"] == "queued"
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 1
