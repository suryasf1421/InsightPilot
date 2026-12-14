"""SQLite app.db with WAL, foreign keys, busy timeout and transactional migrations (SRS §3.3)."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS documents (
      doc_id TEXT PRIMARY KEY, relpath TEXT NOT NULL UNIQUE, filename TEXT NOT NULL, title TEXT NOT NULL, type TEXT NOT NULL,
      format TEXT NOT NULL, product TEXT NOT NULL, version TEXT NOT NULL, effective_date TEXT, source_hash TEXT NOT NULL,
      metadata_hash TEXT, indexed_hash TEXT, index_generation INTEGER, chunk_count INTEGER NOT NULL DEFAULT 0, indexed_at TEXT,
      status TEXT NOT NULL, last_change TEXT, deleted_at TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS chunks (
      generation INTEGER NOT NULL, chunk_id TEXT NOT NULL, doc_id TEXT NOT NULL REFERENCES documents(doc_id), ordinal INTEGER NOT NULL,
      section TEXT NOT NULL, page INTEGER NOT NULL, text TEXT NOT NULL, text_hash TEXT NOT NULL, prev_id TEXT, next_id TEXT,
      metadata_json TEXT NOT NULL, PRIMARY KEY (generation, chunk_id));
    CREATE INDEX IF NOT EXISTS ix_chunks_doc ON chunks(doc_id, generation);
    CREATE TABLE IF NOT EXISTS emb_cache (key TEXT PRIMARY KEY, dim INTEGER NOT NULL, vector BLOB NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (session_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, title TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS turns (
      session_id TEXT NOT NULL REFERENCES sessions(session_id), turn_no INTEGER NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL,
      created_at TEXT NOT NULL, citations_json TEXT NOT NULL DEFAULT '[]', stats_json TEXT NOT NULL DEFAULT '{}', request_id TEXT,
      PRIMARY KEY (session_id, turn_no), UNIQUE (session_id, request_id, role));
    CREATE TABLE IF NOT EXISTS datasets (
      dataset_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, kind TEXT NOT NULL, relpath TEXT NOT NULL, sha256 TEXT NOT NULL,
      created_at TEXT NOT NULL, schema_json TEXT NOT NULL, row_counts TEXT NOT NULL, source_hashes TEXT NOT NULL, validation_json TEXT NOT NULL DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS runs (
      run_id TEXT PRIMARY KEY, objective TEXT NOT NULL, dataset_id TEXT NOT NULL REFERENCES datasets(dataset_id), dataset_hash TEXT NOT NULL,
      index_generation INTEGER, status TEXT NOT NULL, stop_reason TEXT, limits_json TEXT NOT NULL, usage_json TEXT NOT NULL DEFAULT '{}',
      counters_json TEXT NOT NULL DEFAULT '{}', plan_json TEXT NOT NULL DEFAULT '[]', scratchpad_json TEXT NOT NULL DEFAULT '[]',
      warnings_json TEXT NOT NULL DEFAULT '[]', active_ms INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      checkpoint_id TEXT, partial INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 0, request_id TEXT UNIQUE,
      stop_requested INTEGER NOT NULL DEFAULT 0, model TEXT, error TEXT);
    CREATE TABLE IF NOT EXISTS drafts (
      run_id TEXT NOT NULL REFERENCES runs(run_id), draft_version INTEGER NOT NULL, markdown BLOB NOT NULL, sha256 TEXT NOT NULL,
      size_bytes INTEGER NOT NULL, verified_json TEXT NOT NULL, warnings_json TEXT NOT NULL, created_at TEXT NOT NULL, partial INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY (run_id, draft_version));
    CREATE TABLE IF NOT EXISTS approvals (
      run_id TEXT NOT NULL REFERENCES runs(run_id), draft_version INTEGER NOT NULL, decision TEXT NOT NULL, approver TEXT NOT NULL,
      sha256 TEXT NOT NULL, token_hash TEXT, nonce TEXT, decided_at TEXT NOT NULL, write_status TEXT NOT NULL, report_relpath TEXT, error TEXT,
      PRIMARY KEY (run_id, draft_version));
    CREATE UNIQUE INDEX IF NOT EXISTS ux_final_report ON approvals(run_id) WHERE decision = 'approve';
    CREATE TABLE IF NOT EXISTS jobs (job_id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, progress_json TEXT NOT NULL DEFAULT '{}',
      result_json TEXT NOT NULL DEFAULT '{}', error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, started_at TEXT, ended_at TEXT);
    CREATE TABLE IF NOT EXISTS events (
      scope_id TEXT NOT NULL, seq INTEGER NOT NULL, timestamp TEXT NOT NULL, elapsed_ms INTEGER NOT NULL, node TEXT NOT NULL,
      event_type TEXT NOT NULL, detail TEXT NOT NULL, payload_json TEXT NOT NULL, latency_ms INTEGER, usage_json TEXT, call_id TEXT,
      request_id TEXT, PRIMARY KEY (scope_id, seq));
    CREATE TABLE IF NOT EXISTS idempotency (request_id TEXT PRIMARY KEY, operation TEXT NOT NULL, body_sha256 TEXT NOT NULL,
      response_json TEXT NOT NULL, http_status INTEGER NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS index_jobs_log (job_id TEXT PRIMARY KEY, summary_json TEXT NOT NULL, created_at TEXT NOT NULL);
    """,
    # v2: model-written summary of uploaded CSV / Excel datasets
    """
    ALTER TABLE datasets ADD COLUMN description TEXT;
    """,
    # v3: run history and approval pagination
    """
    CREATE INDEX ix_runs_created ON runs(created_at DESC, run_id DESC);
    CREATE INDEX ix_runs_status_updated ON runs(status, updated_at DESC, run_id DESC);
    ALTER TABLE documents ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
    """,
    # v4: durable queue and request replay
    """
    ALTER TABLE runs ADD COLUMN request_hash TEXT;
    ALTER TABLE runs ADD COLUMN started_at TEXT;
    UPDATE runs SET started_at=created_at WHERE status!='Queued';
    """,
]


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id() -> str:
    return str(uuid.uuid4())


class Database:
    """Thread-safe wrapper: one connection per thread, explicit transactions."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self.migrate()

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(str(self.path), timeout=5, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=5000")
            self._local.conn = c
        return c

    def migrate(self) -> None:
        c = self._conn()
        ok = c.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise RuntimeError(f"app.db integrity check failed ({ok}); restore from backup - no silent reset")
        ver = c.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[ver:], start=ver + 1):
            with self.tx() as t:
                t.executescript_safe(sql)
                t.execute(f"PRAGMA user_version={i}")

    @contextmanager
    def tx(self) -> Iterator["Tx"]:
        with self._write_lock:
            c = self._conn()
            c.execute("BEGIN IMMEDIATE")
            try:
                yield Tx(c)
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    def one(self, sql: str, params: tuple | list = ()) -> dict | None:
        r = self._conn().execute(sql, params).fetchone()
        return dict(r) if r else None

    def all(self, sql: str, params: tuple | list = ()) -> list[dict]:
        return [dict(r) for r in self._conn().execute(sql, params).fetchall()]

    def scalar(self, sql: str, params: tuple | list = ()) -> Any:
        r = self._conn().execute(sql, params).fetchone()
        return r[0] if r else None

    def execute(self, sql: str, params: tuple | list = ()) -> None:
        with self.tx() as t:
            t.execute(sql, params)

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        v = self.scalar("SELECT value FROM meta WHERE key=?", (key,))
        return v if v is not None else default

    def set_meta(self, key: str, value: str) -> None:
        self.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


class Tx:
    def __init__(self, c: sqlite3.Connection) -> None:
        self.c = c

    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        return self.c.execute(sql, params)

    def executemany(self, sql: str, rows: list) -> None:
        self.c.executemany(sql, rows)

    def one(self, sql: str, params: tuple | list = ()) -> dict | None:
        r = self.c.execute(sql, params).fetchone()
        return dict(r) if r else None

    def executescript_safe(self, script: str) -> None:
        for stmt in [s.strip() for s in script.split(";") if s.strip()]:
            self.c.execute(stmt)


def dumps(o: Any) -> str:
    return json.dumps(o, sort_keys=True, default=str, ensure_ascii=False)
