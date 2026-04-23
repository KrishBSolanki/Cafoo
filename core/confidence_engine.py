"""
Confidence Engine — weighted scoring system for emission estimates.

Computes a composite confidence score from four dimensions:
  1. Data completeness — fraction of required fields present
  2. Source reliability — trust level of data sources used
  3. Consistency — agreement between reported and estimated values
  4. Recency — age of the data sources

Each dimension is scored 0-100 and combined with configurable weights.

Confidence bands:
  HIGH   (80 – 100): Multiple corroborated data points, primary sources
  MEDIUM (50 –  79): Partial data, some assumptions, secondary sources
  LOW    (  0 –  49): Heavy assumptions, stale data, major gaps
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


class ConfidenceBand(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


# ── Default Weights ───────────────────────────────────────────────

DEFAULT_WEIGHTS = {
    "data_completeness": 0.35,
    "source_reliability": 0.25,
    "consistency": 0.25,
    "recency": 0.15,
}

# Source trust ranks (0.0 – 1.0)
SOURCE_TRUST = {
    "sustainability_report_pdf": 0.90,
    "10k_filing": 0.95,
    "cdp_disclosure": 0.92,
    "company_press_release": 0.70,
    "news_article": 0.50,
    "company_profile": 0.60,
    "seed_data": 0.55,
    "global_fallback": 0.30,
    "api_realtime": 0.85,
    "static_seed": 0.65,
    "industry_baseline": 0.55,
    "assumed": 0.20,
    "unknown": 0.30,
}


@dataclass
class DimensionScore:
    """Score for a single confidence dimension."""
    name: str
    score: float  # 0.0 – 100.0
    weight: float
    details: str = ""

    @property
    def weighted(self) -> float:
        return self.score * self.weight


@dataclass
class ConfidenceResult:
    """Full confidence assessment."""
    composite_score: float = 0.0
    band: ConfidenceBand = ConfidenceBand.LOW
    dimensions: list[DimensionScore] = field(default_factory=list)
    penalties: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "composite_score": round(self.composite_score, 1),
            "band": self.band.value,
            "dimensions": [
                {
                    "name": d.name,
                    "score": round(d.score, 1),
                    "weight": d.weight,
                    "weighted_score": round(d.weighted, 1),
                    "details": d.details,
                }
                for d in self.dimensions
            ],
            "penalties": self.penalties,
        }


class ConfidenceEngine:
    """
    Computes weighted confidence scores for pipeline results.

    Usage:
        engine = ConfidenceEngine()
        result = engine.compute(context)
        # result.composite_score → 0–100
        # result.band → HIGH | MEDIUM | LOW
    """

    def __init__(self, weights: dict[str, float] | None = None):
        self.weights = weights or dict(DEFAULT_WEIGHTS)
        total = sum(self.weights.values())
        if abs(total - 1.0) > 0.01:
            # Normalize weights to sum to 1.0
            for k in self.weights:
                self.weights[k] /= total

    def compute(self, context: dict[str, Any]) -> ConfidenceResult:
        """
        Compute composite confidence from pipeline context.

        Args:
            context: Pipeline context containing accumulated agent outputs.

        Returns:
            ConfidenceResult with composite score, band, and breakdowns.
        """
        dimensions = []
        penalties = []

        # ── Dimension 1: Data Completeness ────────────────────────
        completeness = self._score_completeness(context)
        dimensions.append(DimensionScore(
            name="data_completeness",
            score=completeness["score"],
            weight=self.weights["data_completeness"],
            details=completeness["details"],
        ))

        # ── Dimension 2: Source Reliability ───────────────────────
        reliability = self._score_reliability(context)
        dimensions.append(DimensionScore(
            name="source_reliability",
            score=reliability["score"],
            weight=self.weights["source_reliability"],
            details=reliability["details"],
        ))

        # ── Dimension 3: Consistency ─────────────────────────────
        consistency = self._score_consistency(context)
        dimensions.append(DimensionScore(
            name="consistency",
            score=consistency["score"],
            weight=self.weights["consistency"],
            details=consistency["details"],
        ))

        # ── Dimension 4: Recency ─────────────────────────────────
        recency = self._score_recency(context)
        dimensions.append(DimensionScore(
            name="recency",
            score=recency["score"],
            weight=self.weights["recency"],
            details=recency["details"],
        ))

        # ── Composite Score ──────────────────────────────────────
        raw_score = sum(d.weighted for d in dimensions)

        # ── Penalties ────────────────────────────────────────────
        audit = context.get("audit", {})
        flags = audit.get("flags", [])

        critical_count = sum(
            1 for f in flags
            if (f.get("severity") if isinstance(f, dict) else getattr(f, "severity", "")) in ("critical", "CRITICAL")
        )
        if critical_count > 0:
            penalty = min(20, critical_count * 8)
            penalties.append({
                "reason": f"{critical_count} critical audit flag(s)",
                "penalty": penalty,
            })
            raw_score -= penalty

        anomaly = context.get("inference", {}).get("anomaly_flag")
        if anomaly:
            penalty = 10
            penalties.append({
                "reason": f"Anomaly detected: {anomaly}",
                "penalty": penalty,
            })
            raw_score -= penalty

        # Clamp
        composite = max(5.0, min(100.0, raw_score))

        # ── Band Classification ──────────────────────────────────
        if composite >= 80:
            band = ConfidenceBand.HIGH
        elif composite >= 50:
            band = ConfidenceBand.MEDIUM
        else:
            band = ConfidenceBand.LOW

        result = ConfidenceResult(
            composite_score=composite,
            band=band,
            dimensions=dimensions,
            penalties=penalties,
        )

        logger.info(
            "confidence_computed",
            score=round(composite, 1),
            band=band.value,
            dimensions={d.name: round(d.score, 1) for d in dimensions},
        )
        return result

    # ── Dimension Scorers ─────────────────────────────────────────

    def _score_completeness(self, ctx: dict) -> dict:
        """Score based on how many required data fields are present."""
        required_fields = [
            ("emissions.scope_1_emissions", ctx.get("emissions", {}).get("scope_1_emissions")),
            ("emissions.scope_2_emissions", ctx.get("emissions", {}).get("scope_2_emissions")),
            ("emissions.scope_3_emissions", ctx.get("emissions", {}).get("scope_3_emissions")),
            ("extracted_metrics.pue", ctx.get("extracted_metrics", {}).get("pue")),
            ("extracted_metrics.renewable_pct", ctx.get("extracted_metrics", {}).get("renewable_pct")),
            ("extracted_metrics.energy_usage_gwh", ctx.get("extracted_metrics", {}).get("energy_usage_gwh")),
            ("data_centers", ctx.get("data_centers")),
            ("weighted_intensity_known", ctx.get("weighted_intensity", 436) != 436),
        ]

        present = sum(1 for name, val in required_fields if val)
        total = len(required_fields)
        score = (present / total) * 100
        details = f"{present}/{total} required fields present"
        return {"score": score, "details": details}

    def _score_reliability(self, ctx: dict) -> dict:
        """Score based on trust level of data sources used."""
        sources = ctx.get("parser_sources", [])
        metrics = ctx.get("extracted_metrics", {})

        if not sources and not metrics:
            return {"score": 20, "details": "No data sources found"}

        trust_scores = []

        # Score each source URL
        for src in sources:
            src_lower = src.lower()
            if ".pdf" in src_lower:
                trust_scores.append(SOURCE_TRUST["sustainability_report_pdf"])
            elif "sec.gov" in src_lower or "10-k" in src_lower:
                trust_scores.append(SOURCE_TRUST["10k_filing"])
            elif "cdp" in src_lower:
                trust_scores.append(SOURCE_TRUST["cdp_disclosure"])
            else:
                trust_scores.append(SOURCE_TRUST["news_article"])

        # Score each metric source
        for name, metric in metrics.items():
            if isinstance(metric, dict):
                src = metric.get("source", "unknown")
                if src in SOURCE_TRUST:
                    trust_scores.append(SOURCE_TRUST[src])
                elif "profile" in src.lower() or "seed" in src.lower():
                    trust_scores.append(SOURCE_TRUST["company_profile"])
                else:
                    trust_scores.append(SOURCE_TRUST.get("unknown", 0.3))

        if not trust_scores:
            return {"score": 30, "details": "No scoreable sources"}

        avg_trust = sum(trust_scores) / len(trust_scores)
        score = avg_trust * 100
        details = f"Average trust across {len(trust_scores)} sources: {avg_trust:.2f}"
        return {"score": min(95, score), "details": details}

    def _score_consistency(self, ctx: dict) -> dict:
        """Score based on agreement between reported and estimated values."""
        comparison = ctx.get("inference", {}).get("comparison_with_reported")

        if not comparison:
            # No comparison possible — neutral score
            return {"score": 50, "details": "No reported-vs-estimated comparison available"}

        discrepancy_pct = comparison.get("discrepancy_pct", 0)

        if discrepancy_pct <= 10:
            score = 95
            details = f"Excellent agreement: {discrepancy_pct:.1f}% discrepancy"
        elif discrepancy_pct <= 20:
            score = 75
            details = f"Good agreement: {discrepancy_pct:.1f}% discrepancy"
        elif discrepancy_pct <= 35:
            score = 50
            details = f"Moderate discrepancy: {discrepancy_pct:.1f}%"
        elif discrepancy_pct <= 50:
            score = 30
            details = f"Poor agreement: {discrepancy_pct:.1f}% discrepancy"
        else:
            score = 10
            details = f"Major inconsistency: {discrepancy_pct:.1f}% discrepancy"

        return {"score": score, "details": details}

    def _score_recency(self, ctx: dict) -> dict:
        """Score based on how recent the data sources are."""
        year = ctx.get("year", 2024)
        current_year = datetime.now(timezone.utc).year

        age = current_year - year

        if age <= 1:
            score = 95
            details = f"Data from {year} (current/recent year)"
        elif age <= 2:
            score = 80
            details = f"Data from {year} ({age} years old)"
        elif age <= 3:
            score = 60
            details = f"Data from {year} ({age} years old)"
        elif age <= 5:
            score = 40
            details = f"Data from {year} ({age} years old — aging)"
        else:
            score = 20
            details = f"Data from {year} ({age} years old — stale)"

        return {"score": score, "details": details}

    # ── Utilities ─────────────────────────────────────────────────

    @staticmethod
    def classify(score: float) -> ConfidenceBand:
        """Classify a score into a confidence band."""
        if score >= 80:
            return ConfidenceBand.HIGH
        elif score >= 50:
            return ConfidenceBand.MEDIUM
        return ConfidenceBand.LOW
