"""SQLite persistence: runs, tasks, events and the shared memo.

Notes written by agents enter as 'draft'; they only become part of the
permanent shared memory when the user approves them ('approved').
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    request TEXT NOT NULL,
    project TEXT,
    status TEXT NOT NULL,
    plan_json TEXT,
    report_path TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    title TEXT NOT NULL,
    role TEXT NOT NULL,
    capability TEXT NOT NULL,
    worker TEXT,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    output_path TEXT,
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (run_id, id)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, seq);
CREATE TABLE IF NOT EXISTS memos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'rejected')),
    source_run TEXT,
    source_task TEXT,
    source_worker TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS memos_status ON memos(status);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task_id TEXT NOT NULL,
    worker TEXT,
    project TEXT NOT NULL,
    patch_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    stat TEXT NOT NULL,
    files TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('proposed', 'applied', 'rejected')),
    created_at TEXT NOT NULL,
    decided_at TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.root / "team.db", check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        # agents' MCP server processes write to the same database concurrently
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _write(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, args)

    def _read(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    @staticmethod
    def _set_clause(fields: dict, allowed: set[str]) -> str:
        if not fields or set(fields) - allowed:
            raise ValueError(f"Invalid field: {set(fields) - allowed}")
        return ", ".join(f"{k}=?" for k in fields)

    # --- runs -----------------------------------------------------------------
    def create_run(self, request: str, project: str | None) -> str:
        rid = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self._write(
            "INSERT INTO runs (id, request, project, status, created_at) VALUES (?,?,?,?,?)",
            (rid, request, project, "planning", now()),
        )
        self.run_dir(rid).mkdir(parents=True, exist_ok=True)
        return rid

    def run_dir(self, run_id: str) -> Path:
        return self.root / "runs" / run_id

    def update_run(self, run_id: str, **fields) -> None:
        sets = self._set_clause(fields, {"status", "plan_json", "report_path", "finished_at"})
        self._write(f"UPDATE runs SET {sets} WHERE id=?", (*fields.values(), run_id))

    def get_run(self, run_id: str) -> sqlite3.Row | None:
        r = self._read("SELECT * FROM runs WHERE id=?", (run_id,))
        return r[0] if r else None

    def list_runs(self, limit: int = 20) -> list[sqlite3.Row]:
        return self._read("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))

    # --- tasks ----------------------------------------------------------------
    def add_task(self, run_id: str, t) -> None:
        self._write(
            "INSERT INTO tasks (run_id, id, title, role, capability, worker, status) VALUES (?,?,?,?,?,?,?)",
            (run_id, t.id, t.title, t.role, t.capability, t.worker, "pending"),
        )

    def update_task(self, run_id: str, task_id: str, **fields) -> None:
        sets = self._set_clause(fields, {"worker", "status", "attempt", "output_path", "error", "started_at", "finished_at"})
        self._write(f"UPDATE tasks SET {sets} WHERE run_id=? AND id=?", (*fields.values(), run_id, task_id))

    def tasks(self, run_id: str) -> list[sqlite3.Row]:
        return self._read("SELECT * FROM tasks WHERE run_id=? ORDER BY rowid", (run_id,))

    # --- events ---------------------------------------------------------------
    def event(self, run_id: str, kind: str, **data) -> None:
        self._write(
            "INSERT INTO events (run_id, at, kind, data) VALUES (?,?,?,?)",
            (run_id, now(), kind, json.dumps(data, ensure_ascii=False, default=str)),
        )

    def events(self, run_id: str) -> list[sqlite3.Row]:
        return self._read("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))

    # --- memo -----------------------------------------------------------------
    def add_memo(self, content: str, status: str = "draft", run: str | None = None,
                 task: str | None = None, worker: str | None = None) -> int:
        c = self._write(
            "INSERT INTO memos (content, status, source_run, source_task, source_worker, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (content.strip(), status, run, task, worker, now()),
        )
        return int(c.lastrowid)

    def set_memo_status(self, memo_id: int, status: str) -> bool:
        return self._write("UPDATE memos SET status=? WHERE id=?", (status, memo_id)).rowcount == 1

    def memos(self, status: str | None = None, run: str | None = None) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM memos WHERE 1=1", []
        if status:
            sql += " AND status=?"
            args.append(status)
        if run:
            sql += " AND source_run=?"
            args.append(run)
        return self._read(sql + " ORDER BY id", tuple(args))


    # --- code changes (patches proposed by writing agents) ---------------------
    def add_change(self, run_id: str, task_id: str, worker: str | None, project: str, patch_path: str,
                   sha256: str, stat: str, files: list[str]) -> int:
        c = self._write(
            "INSERT INTO changes (run_id, task_id, worker, project, patch_path, sha256, stat, files, status,"
            " created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (run_id, task_id, worker, project, patch_path, sha256, stat, json.dumps(files), "proposed", now()),
        )
        return int(c.lastrowid)

    def get_change(self, change_id: int) -> sqlite3.Row | None:
        r = self._read("SELECT * FROM changes WHERE id=?", (change_id,))
        return r[0] if r else None

    def changes(self, status: str | None = None, run: str | None = None) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM changes WHERE 1=1", []
        if status:
            sql += " AND status=?"
            args.append(status)
        if run:
            sql += " AND run_id=?"
            args.append(run)
        return self._read(sql + " ORDER BY id", tuple(args))

    def set_change_status(self, change_id: int, status: str) -> bool:
        """Only a proposed change can be decided, and only once."""
        return self._write("UPDATE changes SET status=?, decided_at=? WHERE id=? AND status='proposed'",
                           (status, now(), change_id)).rowcount == 1


_MEMO_SECTION = re.compile(r"^#{1,3}\s*MEMO\s*$(.*?)(?=^#{1,3}\s|\Z)", re.MULTILINE | re.DOTALL | re.IGNORECASE)


def extract_memos(text: str) -> list[str]:
    """Extract bullet points from the '## MEMO' section of an agent's output."""
    notes: list[str] = []
    for block in _MEMO_SECTION.findall(text):
        for line in block.splitlines():
            s = line.strip()
            if s[:1] in "-*•" and len(s) > 2:
                notes.append(s[1:].strip())
    return notes
