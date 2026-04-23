"""Audit result model — validation, scoring, and flagging."""

from __future__ import annotations
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class AuditFlag(BaseModel):
    """A single audit finding."""
    code: str  # e.g., "RENEWABLE_MISMATCH", "SCOPE3_MISSING"
    severity: Severity
    message: str
    details: Optional[str] = None
    reported_value: Optional[float] = None
    estimated_value: Optional[float] = None
    source: Optional[str] = None


class AuditResult(BaseModel):
    """Output of the Auditor Agent."""
    company: str
    year: int

    # Scores (0-100)
    transparency_score: float = Field(default=0.0, ge=0.0, le=100.0)
    confidence_score: float = Field(default=0.0, ge=0.0, le=100.0)
    data_completeness: float = Field(default=0.0, ge=0.0, le=100.0)

    # Discrepancy analysis
    discrepancy_score: float = Field(default=0.0, ge=0.0)
    reported_vs_estimated: dict[str, dict] = Field(default_factory=dict)

    # Flags
    flags: list[AuditFlag] = Field(default_factory=list)
    greenwashing_risk: str = "unknown"  # low | medium | high | unknown

    # What is known vs assumed
    known_facts: list[str] = Field(default_factory=list)
    assumptions_made: list[str] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)

    # YoY comparison
    yoy_trend: Optional[dict] = None  # {"2022": 10.5, "2023": 11.2, "2024": 12.4}

    # Sources used for validation
    validation_sources: list[str] = Field(default_factory=list)

    @property
    def critical_flags(self) -> list[AuditFlag]:
        return [f for f in self.flags if f.severity == Severity.CRITICAL]

    @property
    def has_critical_issues(self) -> bool:
        return len(self.critical_flags) > 0

    @property
    def overall_rating(self) -> str:
        avg = (self.transparency_score + self.confidence_score + self.data_completeness) / 3
        if avg >= 80:
            return "HIGH"
        elif avg >= 60:
            return "MEDIUM"
        elif avg >= 40:
            return "LOW"
        return "VERY_LOW"
