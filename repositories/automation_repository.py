"""Local storage for workflow automation: run log, processed events, onboarding tasks, connection status.

SQLite (Python standard library) because two processes write to it: the Streamlit app (manual triggers) and
the automation API (results reported by n8n). It holds no employee records - only workflow bookkeeping.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from models.automation import OnboardingTask, RunFinishRequest, RunStartRequest, WorkflowRun

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    request_id TEXT PRIMARY KEY,
    workflow TEXT NOT NULL,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL,
    data_mode TEXT NOT NULL,
    triggered_by TEXT,
    n8n_execution_id TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    summary TEXT NOT NULL DEFAULT '',
    error TEXT
);
CREATE INDEX IF NOT EXISTS ix_runs_started ON runs (started_at);
CREATE TABLE IF NOT EXISTS processed_events (
    key TEXT PRIMARY KEY,
    workflow TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS onboarding_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id TEXT NOT NULL,
    title TEXT NOT NULL,
    owner TEXT NOT NULL,
    due_date TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    done_at TEXT,
    done_by TEXT,
    UNIQUE (employee_id, title)
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _iso(value: dt.datetime | dt.date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _dt(value: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(value) if value else None


class AutomationRepository:
    def __init__(self, directory: Path, data_mode: str):
        """One database per data mode, so demo runs and live runs are never mixed."""
        self.data_mode = data_mode
        self.path = Path(directory) / f"automation_{data_mode}.db"
        self._lock = threading.Lock()
        self._ready = False

    @contextmanager
    def _db(self):
        if not self._ready:
            with self._lock:
                if not self._ready:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with sqlite3.connect(self.path, timeout=10) as con:
                        con.execute("PRAGMA journal_mode=WAL")
                        con.executescript(SCHEMA)
                    self._ready = True
        con = sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    # ------------------------------------------------------------------------------------------- runs
    def queue_run(self, run: WorkflowRun) -> bool:
        """Record a trigger sent by the app. False if this request id is already known (duplicate)."""
        with self._db() as con:
            cur = con.execute(
                "INSERT OR IGNORE INTO runs (request_id, workflow, trigger, status, data_mode, triggered_by, "
                "n8n_execution_id, started_at, finished_at, summary, error) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (run.request_id, run.workflow, run.trigger, run.status, run.data_mode, run.triggered_by,
                 run.n8n_execution_id, _iso(run.started_at), _iso(run.finished_at), run.summary, run.error))
            return cur.rowcount == 1

    def start_run(self, req: RunStartRequest, now: dt.datetime) -> bool:
        """n8n starts a run. Returns False when the request id already started (retry / duplicate)."""
        with self._db() as con:
            row = con.execute("SELECT status FROM runs WHERE request_id = ?", (req.request_id,)).fetchone()
            if row is None:
                con.execute(
                    "INSERT INTO runs (request_id, workflow, trigger, status, data_mode, n8n_execution_id, "
                    "started_at) VALUES (?,?,?,?,?,?,?)",
                    (req.request_id, req.workflow, req.trigger, "running", self.data_mode, req.n8n_execution_id,
                     _iso(now)))
                return True
            if row["status"] == "queued":
                con.execute("UPDATE runs SET status = 'running', n8n_execution_id = ?, started_at = ? "
                            "WHERE request_id = ?", (req.n8n_execution_id, _iso(now), req.request_id))
                return True
            return False

    def finish_run(self, req: RunFinishRequest, now: dt.datetime) -> None:
        with self._db() as con:
            cur = con.execute(
                "UPDATE runs SET status = ?, summary = ?, error = ?, finished_at = ?, "
                "n8n_execution_id = COALESCE(?, n8n_execution_id) WHERE request_id = ?",
                (req.status, req.summary, req.error, _iso(now), req.n8n_execution_id, req.request_id))
            if cur.rowcount == 0:
                con.execute(
                    "INSERT INTO runs (request_id, workflow, trigger, status, data_mode, n8n_execution_id, "
                    "started_at, finished_at, summary, error) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (req.request_id, req.workflow, "schedule", req.status, self.data_mode, req.n8n_execution_id,
                     _iso(now), _iso(now), req.summary, req.error))

    def fail_run(self, request_id: str, error: str, now: dt.datetime) -> None:
        with self._db() as con:
            con.execute("UPDATE runs SET status = 'failed', error = ?, finished_at = ? WHERE request_id = ?",
                        (error, _iso(now), request_id))

    def get_run(self, request_id: str) -> WorkflowRun | None:
        with self._db() as con:
            row = con.execute("SELECT * FROM runs WHERE request_id = ?", (request_id,)).fetchone()
        return self._run(row) if row else None

    def list_runs(self, workflow: str | None = None, limit: int = 1000) -> list[WorkflowRun]:
        sql, args = "SELECT * FROM runs", []
        if workflow:
            sql, args = sql + " WHERE workflow = ?", [workflow]
        with self._db() as con:
            rows = con.execute(sql + " ORDER BY started_at DESC LIMIT ?", (*args, limit)).fetchall()
        return [self._run(r) for r in rows]

    @staticmethod
    def _run(row: sqlite3.Row) -> WorkflowRun:
        return WorkflowRun(
            request_id=row["request_id"], workflow=row["workflow"], trigger=row["trigger"], status=row["status"],
            data_mode=row["data_mode"], triggered_by=row["triggered_by"], n8n_execution_id=row["n8n_execution_id"],
            started_at=_dt(row["started_at"]), finished_at=_dt(row["finished_at"]), summary=row["summary"] or "",
            error=row["error"])

    # ------------------------------------------------------------------------------------------- events
    def mark_event(self, key: str, workflow: str, now: dt.datetime) -> bool:
        """True the first time an event key is seen; False for a duplicate."""
        with self._db() as con:
            cur = con.execute("INSERT OR IGNORE INTO processed_events (key, workflow, created_at) VALUES (?,?,?)",
                              (key, workflow, _iso(now)))
            return cur.rowcount == 1

    def has_event(self, key: str) -> bool:
        with self._db() as con:
            return con.execute("SELECT 1 FROM processed_events WHERE key = ?", (key,)).fetchone() is not None

    def unmark_event(self, key: str) -> None:
        with self._db() as con:
            con.execute("DELETE FROM processed_events WHERE key = ?", (key,))

    # ------------------------------------------------------------------------------------------- onboarding
    def add_tasks(self, employee_id: str, tasks: list[tuple[str, str, dt.date]]) -> int:
        """Create onboarding tasks (title, owner, due date); existing ones are kept. Returns how many are new."""
        with self._db() as con:
            created = 0
            for title, owner, due in tasks:
                cur = con.execute("INSERT OR IGNORE INTO onboarding_tasks (employee_id, title, owner, due_date) "
                                  "VALUES (?,?,?,?)", (employee_id, title, owner, due.isoformat()))
                created += cur.rowcount
            return created

    def tasks(self, employee_id: str | None = None, pending_only: bool = False) -> list[OnboardingTask]:
        sql, args = "SELECT * FROM onboarding_tasks WHERE 1=1", []
        if employee_id:
            sql, args = sql + " AND employee_id = ?", [employee_id]
        if pending_only:
            sql += " AND done = 0"
        with self._db() as con:
            rows = con.execute(sql + " ORDER BY due_date, id", args).fetchall()
        return [OnboardingTask(id=r["id"], employee_id=r["employee_id"], title=r["title"], owner=r["owner"],
                               due_date=dt.date.fromisoformat(r["due_date"]), done=bool(r["done"]),
                               done_at=_dt(r["done_at"]), done_by=r["done_by"]) for r in rows]

    def set_task_done(self, task_id: int, done: bool, by: str | None, now: dt.datetime) -> bool:
        with self._db() as con:
            cur = con.execute("UPDATE onboarding_tasks SET done = ?, done_at = ?, done_by = ? WHERE id = ?",
                              (int(done), _iso(now) if done else None, by if done else None, task_id))
            return cur.rowcount == 1

    # ------------------------------------------------------------------------------------------- key/value
    def get_value(self, key: str) -> str | None:
        with self._db() as con:
            row = con.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_value(self, key: str, value: str) -> None:
        with self._db() as con:
            con.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, value))
