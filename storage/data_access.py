"""
Data Access Layer — unified interface for persistence operations.

Wraps MemoryStore + file-based storage into a single, agent-friendly
interface that supports:
- Pipeline run CRUD
- Extracted data queries
- Decision/assumption audit trails
- Temporal YoY queries
- Report loading/saving
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import structlog

from config.settings import settings
from core.memory import MemoryStore

logger = structlog.get_logger(__name__)


class DataAccess:
    """Unified persistence facade used by agents and the orchestrator."""

    def __init__(self, memory: MemoryStore | None = None):
        self.memory = memory or MemoryStore()
        self.reports_dir = settings.reports_dir
        self.reports_dir.mkdir(parents=True, exist_ok=True)

    # ── Pipeline Runs ──────────────────────────────────────────

    def create_run(self, company: str, year: int) -> str:
        return self.memory.create_run(company, year)

    def complete_run(self, run_id: str, confidence: float,
                     result: dict) -> None:
        self.memory.update_run(
            run_id, status="completed",
            final_confidence=confidence, result=result,
        )

    def fail_run(self, run_id: str, error: str) -> None:
        self.memory.update_run(run_id, status="failed")

    def get_latest_run(self, company: str, year: int) -> Optional[dict]:
        return self.memory.get_latest_run(company, year)

    # ── Extracted Data ─────────────────────────────────────────

    def store(self, run_id: str, agent: str, data_type: str,
              data: dict, **kwargs) -> str:
        return self.memory.store_extracted(
            run_id, agent, data_type, data, **kwargs
        )

    def query(self, run_id: str, data_type: str | None = None) -> list[dict]:
        return self.memory.get_extracted(run_id, data_type)

    # ── Audit Trail ────────────────────────────────────────────

    def log_decision(self, run_id: str, agent: str, decision: str,
                     reasoning: str | None = None,
                     inputs: dict | None = None) -> None:
        self.memory.log_decision(run_id, agent, decision, reasoning, inputs)

    def log_assumption(self, run_id: str, agent: str, assumption: str,
                       basis: str | None = None,
                       impact: str | None = None) -> None:
        self.memory.log_assumption(run_id, agent, assumption, basis, impact)

    def get_assumptions(self, run_id: str) -> list[dict]:
        return self.memory.get_assumptions(run_id)

    # ── Temporal ───────────────────────────────────────────────

    def store_temporal(self, company: str, year: int, metric: str,
                       value: float, unit: str | None = None,
                       source: str | None = None) -> None:
        self.memory.store_temporal(company, year, metric, value, unit, source)

    def get_yoy(self, company: str, metric: str,
                years: int = 5) -> list[dict]:
        return self.memory.get_temporal(company, metric, years)

    # ── Reports ────────────────────────────────────────────────

    def save_report(self, report: dict, company: str, year: int) -> Path:
        filename = f"{company.lower().replace(' ', '_')}_{year}_report.json"
        filepath = self.reports_dir / filename
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)
        logger.info("report_saved", path=str(filepath))
        return filepath

    def load_report(self, company: str, year: int) -> Optional[dict]:
        filename = f"{company.lower().replace(' ', '_')}_{year}_report.json"
        filepath = self.reports_dir / filename
        if filepath.exists():
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        return None

    def list_reports(self) -> list[dict]:
        reports = []
        for f in sorted(self.reports_dir.glob("*.json"), reverse=True):
            try:
                with open(f, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                reports.append({
                    "filename": f.name,
                    "company": data.get("company", "Unknown"),
                    "year": data.get("year"),
                    "confidence": data.get("confidence_score", 0),
                    "generated_at": data.get("meta", {}).get("generated_at", ""),
                })
            except Exception:
                reports.append({"filename": f.name, "error": "parse_failed"})
        return reports
