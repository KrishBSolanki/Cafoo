"""
Persistent memory store for the CarbonEmit pipeline.

Stores past pipeline runs, extracted data, agent decisions,
assumptions, and temporal data for YoY comparisons.
Uses SQLite for persistence + in-memory cache for hot data.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import structlog

logger = structlog.get_logger(__name__)


class MemoryStore:
    """Dual-layer memory: SQLite persistence + in-memory working set."""

    def __init__(self, db_path: str | Path = "data/carbonemit_memory.db"):
        self.db_path = db_path
        self._is_memory = str(db_path) == ":memory:"
        self._persistent_conn: Optional[sqlite3.Connection] = None
        if not self._is_memory:
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._working_memory: dict[str, Any] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        """Get a database connection. Uses persistent conn for :memory: DBs."""
        if self._is_memory:
            if self._persistent_conn is None:
                self._persistent_conn = sqlite3.connect(":memory:")
            return self._persistent_conn
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    id TEXT PRIMARY KEY, company TEXT NOT NULL,
                    year INTEGER NOT NULL, started_at TEXT NOT NULL,
                    completed_at TEXT, status TEXT DEFAULT 'running',
                    retry_count INTEGER DEFAULT 0, final_confidence REAL,
                    result_json TEXT
                );
                CREATE TABLE IF NOT EXISTS extracted_data (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    agent TEXT NOT NULL, data_type TEXT NOT NULL,
                    data_json TEXT NOT NULL, source_url TEXT,
                    confidence REAL, extracted_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES pipeline_runs(id)
                );
                CREATE TABLE IF NOT EXISTS agent_decisions (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    agent TEXT NOT NULL, decision TEXT NOT NULL,
                    reasoning TEXT, inputs_json TEXT, timestamp TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES pipeline_runs(id)
                );
                CREATE TABLE IF NOT EXISTS assumptions (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    agent TEXT NOT NULL, assumption TEXT NOT NULL,
                    basis TEXT, impact TEXT, timestamp TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES pipeline_runs(id)
                );
                CREATE TABLE IF NOT EXISTS temporal_data (
                    id TEXT PRIMARY KEY, company TEXT NOT NULL,
                    year INTEGER NOT NULL, metric_name TEXT NOT NULL,
                    metric_value REAL NOT NULL, unit TEXT, source TEXT,
                    recorded_at TEXT NOT NULL,
                    UNIQUE(company, year, metric_name, source)
                );
                CREATE INDEX IF NOT EXISTS idx_runs_company ON pipeline_runs(company, year);
                CREATE INDEX IF NOT EXISTS idx_extracted_run ON extracted_data(run_id);
                CREATE INDEX IF NOT EXISTS idx_temporal ON temporal_data(company, year);
            """)

    # ── Working Memory ─────────────────────────────────────────────
    def set(self, key: str, value: Any) -> None:
        self._working_memory[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self._working_memory.get(key, default)

    def get_all(self) -> dict[str, Any]:
        return dict(self._working_memory)

    def clear_working(self) -> None:
        self._working_memory.clear()

    # ── Pipeline Runs ──────────────────────────────────────────────
    def create_run(self, company: str, year: int) -> str:
        run_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO pipeline_runs (id, company, year, started_at) VALUES (?,?,?,?)",
                (run_id, company, year, now))
        return run_id

    def update_run(self, run_id: str, status: str | None = None,
                   retry_count: int | None = None,
                   final_confidence: float | None = None,
                   result: dict | None = None) -> None:
        updates, params = [], []
        if status:
            updates.append("status = ?"); params.append(status)
        if retry_count is not None:
            updates.append("retry_count = ?"); params.append(retry_count)
        if final_confidence is not None:
            updates.append("final_confidence = ?"); params.append(final_confidence)
        if result is not None:
            updates.append("result_json = ?"); params.append(json.dumps(result, default=str))
        if status in ("completed", "failed"):
            updates.append("completed_at = ?")
            params.append(datetime.now(timezone.utc).isoformat())
        if updates:
            params.append(run_id)
            with self._connect() as conn:
                conn.execute(f"UPDATE pipeline_runs SET {', '.join(updates)} WHERE id = ?", params)

    def get_latest_run(self, company: str, year: int) -> Optional[dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM pipeline_runs WHERE company=? AND year=? ORDER BY started_at DESC LIMIT 1",
                (company, year)).fetchone()
            if row:
                d = dict(row)
                if d.get("result_json"):
                    d["result"] = json.loads(d["result_json"])
                return d
        return None

    # ── Extracted Data ─────────────────────────────────────────────
    def store_extracted(self, run_id: str, agent: str, data_type: str,
                        data: dict, source_url: str | None = None,
                        confidence: float | None = None) -> str:
        record_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO extracted_data (id,run_id,agent,data_type,data_json,source_url,confidence,extracted_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (record_id, run_id, agent, data_type, json.dumps(data, default=str),
                 source_url, confidence, now))
        return record_id

    def get_extracted(self, run_id: str, data_type: str | None = None) -> list[dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            q = "SELECT * FROM extracted_data WHERE run_id = ?"
            p = [run_id]
            if data_type:
                q += " AND data_type = ?"; p.append(data_type)
            rows = conn.execute(q, p).fetchall()
            return [dict(r) | {"data": json.loads(dict(r)["data_json"])} for r in rows]

    # ── Decisions & Assumptions ────────────────────────────────────
    def log_decision(self, run_id: str, agent: str, decision: str,
                     reasoning: str | None = None, inputs: dict | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO agent_decisions (id,run_id,agent,decision,reasoning,inputs_json,timestamp) VALUES (?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), run_id, agent, decision, reasoning,
                 json.dumps(inputs, default=str) if inputs else None, now))

    def log_assumption(self, run_id: str, agent: str, assumption: str,
                       basis: str | None = None, impact: str | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO assumptions (id,run_id,agent,assumption,basis,impact,timestamp) VALUES (?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), run_id, agent, assumption, basis, impact, now))

    def get_assumptions(self, run_id: str) -> list[dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT agent,assumption,basis,impact,timestamp FROM assumptions WHERE run_id=? ORDER BY timestamp",
                (run_id,)).fetchall()
            return [dict(r) for r in rows]

    # ── Temporal Data (YoY) ────────────────────────────────────────
    def store_temporal(self, company: str, year: int, metric_name: str,
                       metric_value: float, unit: str | None = None,
                       source: str | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO temporal_data (id,company,year,metric_name,metric_value,unit,source,recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), company, year, metric_name, metric_value, unit, source, now))

    def get_temporal(self, company: str, metric_name: str, years: int = 5) -> list[dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT year,metric_value,unit,source FROM temporal_data WHERE company=? AND metric_name=? ORDER BY year DESC LIMIT ?",
                (company, metric_name, years)).fetchall()
            return [dict(r) for r in rows]
