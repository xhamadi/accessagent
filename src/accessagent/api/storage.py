"""Scan history in SQLite (stdlib ``sqlite3``). Results themselves are JSON files on disk."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    status TEXT NOT NULL,
    options TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    score REAL,
    issue_count INTEGER,
    pages_scanned INTEGER,
    fixes_verified INTEGER,
    fixes_total INTEGER,
    error TEXT
);
CREATE INDEX IF NOT EXISTS scans_created ON scans (created_at DESC);
CREATE TABLE IF NOT EXISTS llm_usage (
    day TEXT NOT NULL,
    client TEXT NOT NULL,
    calls INTEGER NOT NULL,
    PRIMARY KEY (day, client)
);
"""

Status = str  # queued | running | done | failed


class ScanRecord(BaseModel):
    id: str
    url: str
    status: Status
    options: dict[str, Any]
    created_at: datetime
    finished_at: datetime | None = None
    score: float | None = None
    issue_count: int | None = None
    pages_scanned: int | None = None
    fixes_verified: int | None = None
    fixes_total: int | None = None
    error: str | None = None


class ScanStore:
    """Thread-safe access to the scan history table."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as db:
            db.executescript(SCHEMA)
            # Scans that were running when the server stopped will never finish.
            db.execute(
                "UPDATE scans SET status = 'failed', error = 'server restarted' "
                "WHERE status IN ('queued', 'running')"
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            db = sqlite3.connect(self.path)
            db.row_factory = sqlite3.Row
            try:
                yield db
                db.commit()
            finally:
                db.close()

    def add_llm_calls(self, day: str, client: str, calls: int) -> None:
        """Count LLM calls a client (pseudonymised key) used on ``day``."""
        if calls <= 0:
            return
        with self._connect() as db:
            db.execute(
                "INSERT INTO llm_usage (day, client, calls) VALUES (?, ?, ?) "
                "ON CONFLICT (day, client) DO UPDATE SET calls = calls + excluded.calls",
                (day, client, calls),
            )

    def llm_calls(self, day: str, client: str | None = None) -> int:
        """LLM calls used on ``day``, by everyone or by one client."""
        query = "SELECT COALESCE(SUM(calls), 0) FROM llm_usage WHERE day = ?"
        params: tuple[str, ...] = (day,)
        if client is not None:
            query += " AND client = ?"
            params = (day, client)
        with self._connect() as db:
            return int(db.execute(query, params).fetchone()[0])

    def create(self, scan_id: str, url: str, options: dict[str, Any]) -> ScanRecord:
        record = ScanRecord(
            id=scan_id, url=url, status="queued", options=options, created_at=datetime.now(UTC)
        )
        with self._connect() as db:
            db.execute(
                "INSERT INTO scans (id, url, status, options, created_at) VALUES (?, ?, ?, ?, ?)",
                (scan_id, url, record.status, json.dumps(options), record.created_at.isoformat()),
            )
        return record

    def update(self, scan_id: str, **fields: Any) -> None:
        allowed = set(ScanRecord.model_fields) - {"id", "url", "options", "created_at"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unknown fields: {sorted(unknown)}")
        if not fields:
            return
        values = [v.isoformat() if isinstance(v, datetime) else v for v in fields.values()]
        columns = ", ".join(f"{name} = ?" for name in fields)  # names checked above
        with self._connect() as db:
            db.execute(f"UPDATE scans SET {columns} WHERE id = ?", (*values, scan_id))  # noqa: S608

    def get(self, scan_id: str) -> ScanRecord | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM scans WHERE id = ?", (scan_id,)).fetchone()
        return _record(row) if row else None

    def delete_finished_before(self, cutoff: datetime) -> list[str]:
        """Delete finished scans created before ``cutoff``; return their IDs."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT id FROM scans WHERE status IN ('done', 'failed') AND created_at < ?",
                (cutoff.isoformat(),),
            ).fetchall()
            ids = [row[0] for row in rows]
            db.executemany("DELETE FROM scans WHERE id = ?", [(i,) for i in ids])
            # Daily LLM usage is only needed for today's budget.
            db.execute("DELETE FROM llm_usage WHERE day < ?", (cutoff.date().isoformat(),))
        return ids

    def list(self, limit: int = 50) -> list[ScanRecord]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM scans ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_record(row) for row in rows]


def _record(row: sqlite3.Row) -> ScanRecord:
    data = dict(row)
    data["options"] = json.loads(data["options"])
    return ScanRecord(**data)
