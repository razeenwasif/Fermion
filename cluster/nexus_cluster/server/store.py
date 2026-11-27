"""Jobs persist in SQLite (~/.duet/jobs.db) so a duet-server restart keeps the queue and history."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from ..models import Job

ACTIVE = ("held", "queued", "running")


class JobStore:
    def __init__(self, path: Path | str) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, created_at REAL NOT NULL, data TEXT NOT NULL)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at)")

    def put(self, job: Job) -> Job:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO jobs (id, status, created_at, data) VALUES (?, ?, ?, ?)",
                            (job.id, job.status, job.created_at, job.model_dump_json()))
        return job

    def get(self, job_id: str) -> Job | None:
        with self.lock:
            row = self.db.execute("SELECT data FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return Job.model_validate_json(row[0]) if row else None

    def recent(self, limit: int = 200) -> list[Job]:
        """Active jobs first, then the newest history."""
        with self.lock:
            rows = self.db.execute(
                "SELECT data FROM jobs ORDER BY status IN ('held','queued','running') DESC, created_at DESC LIMIT ?",
                (limit,)).fetchall()
        return [Job.model_validate_json(r[0]) for r in rows]

    def with_status(self, *statuses: str) -> list[Job]:
        marks = ",".join("?" * len(statuses))
        with self.lock:
            rows = self.db.execute(f"SELECT data FROM jobs WHERE status IN ({marks}) ORDER BY created_at",
                                   statuses).fetchall()
        return [Job.model_validate_json(r[0]) for r in rows]

    def delete(self, job_id: str) -> bool:
        with self.lock, self.db:
            cur = self.db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            return cur.rowcount > 0

    def close(self) -> None:
        self.db.close()
