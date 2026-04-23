"""
Auditor Agent — cross-validates, scores, and flags issues.

Responsibilities:
- Compare reported vs inferred emissions
- Check renewable claims against grid data
- Flag anomalies and greenwashing risks
- Assign transparency and confidence scores via ConfidenceEngine
- Track YoY trends
- Benchmark against industry_baselines.json
- Detect: IF deviation > threshold → flag "potential greenwashing"
- Emit: AUDIT_COMPLETE (AUDIT_RESULT)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import structlog

from core.base_agent import BaseAgent
from core.memory import MemoryStore
from core.message_bus import MessageBus, MessageType
from core.confidence_engine import ConfidenceEngine, ConfidenceBand
from models.audit_result import AuditResult, AuditFlag, Severity
from config.settings import settings

logger = structlog.get_logger(__name__)

BASELINES_PATH = Path(__file__).resolve().parent.parent / "data" / "seed" / "industry_baselines.json"


class AuditorAgent(BaseAgent):
    """Validates emissions data and assigns trust scores."""

    name = "auditor"
    description = "Cross-validates emissions data and flags inconsistencies"

    def __init__(self, memory: MemoryStore, bus: MessageBus):
        super().__init__(memory, bus)
        self.confidence_engine = ConfidenceEngine()
        self._industry_baselines = self._load_baselines()

    def _load_baselines(self) -> dict:
        """Load industry baselines from seed data."""
        if BASELINES_PATH.exists():
            with open(BASELINES_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    async def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        company = context["company"]
        year = context["year"]
        run_id = context["run_id"]
        inference = context.get("inference", {})
        emissions = context.get("emissions", {})
        metrics = context.get("extracted_metrics", {})

        self.logger.info("audit_started", company=company)

        flags: list[AuditFlag] = []
        known_facts: list[str] = []
        assumptions_made = list(context.get("assumptions", []))
        data_gaps: list[str] = []

        # ═══════════════════════════════════════════════════════════
        # 1. Reported vs Estimated discrepancy
        # ═══════════════════════════════════════════════════════════
        comparison = inference.get("comparison_with_reported")
        discrepancy_score = 0.0
        if comparison:
            disc_pct = comparison.get("discrepancy_pct", 0)
            discrepancy_score = disc_pct
            known_facts.append(
                f"Reported Scope 2: {comparison['reported']} MtCO2e"
            )
            known_facts.append(
                f"Estimated Scope 2: {comparison['estimated']} MtCO2e"
            )

            if disc_pct > 50:
                flags.append(AuditFlag(
                    code="EXTREME_DISCREPANCY", severity=Severity.CRITICAL,
                    message=f"Reported vs estimated discrepancy is {disc_pct:.1f}% — potential greenwashing",
                    reported_value=comparison["reported"],
                    estimated_value=comparison["estimated"],
                    details="Discrepancy exceeds 50% — warrants investigation",
                ))
                self.log_decision(run_id, "extreme_discrepancy_flagged",
                                  reasoning=f"Discrepancy {disc_pct:.1f}% exceeds 50% threshold",
                                  inputs=comparison)
            elif disc_pct > 30:
                flags.append(AuditFlag(
                    code="LARGE_DISCREPANCY", severity=Severity.CRITICAL,
                    message=f"Reported vs estimated discrepancy is {disc_pct:.1f}%",
                    reported_value=comparison["reported"],
                    estimated_value=comparison["estimated"],
                ))
            elif disc_pct > 15:
                flags.append(AuditFlag(
                    code="MODERATE_DISCREPANCY", severity=Severity.WARNING,
                    message=f"Reported vs estimated discrepancy is {disc_pct:.1f}%",
                    reported_value=comparison["reported"],
                    estimated_value=comparison["estimated"],
                ))
        else:
            data_gaps.append("No reported emissions to compare against")

        # ═══════════════════════════════════════════════════════════
        # 2. Renewable claims validation
        # ═══════════════════════════════════════════════════════════
        reported_renewable = metrics.get("renewable_pct", {}).get("value", 0)
        if reported_renewable >= 100:
            flags.append(AuditFlag(
                code="100PCT_RENEWABLE_CLAIM", severity=Severity.WARNING,
                message="Company claims 100% renewable energy — requires verification",
                details="100% renewable claims often rely on RECs/PPAs, not direct consumption",
            ))
            self.log_decision(run_id, "renewable_claim_flagged",
                              reasoning="100% renewable claim detected — these typically use RECs/PPAs")

            # Check if grid intensity suggests otherwise
            weighted = context.get("weighted_intensity", 0)
            if weighted > 100:
                flags.append(AuditFlag(
                    code="RENEWABLE_GRID_MISMATCH", severity=Severity.WARNING,
                    message=f"Grid intensity ({weighted:.0f} gCO2/kWh) conflicts with 100% renewable claim",
                    details="High grid carbon intensity in DC regions despite renewable claims. "
                            "This suggests renewable matching via certificates rather than direct supply.",
                ))

        # ═══════════════════════════════════════════════════════════
        # 3. Anomaly check from inference
        # ═══════════════════════════════════════════════════════════
        anomaly = inference.get("anomaly_flag")
        if anomaly == "SUSPICIOUSLY_LOW":
            flags.append(AuditFlag(
                code="EMISSIONS_BELOW_BASELINE", severity=Severity.CRITICAL,
                message="Estimated emissions far below industry baseline",
                details="May indicate greenwashing or missing data",
            ))
        elif anomaly == "SUSPICIOUSLY_HIGH":
            flags.append(AuditFlag(
                code="EMISSIONS_ABOVE_BASELINE", severity=Severity.WARNING,
                message="Estimated emissions above industry baseline",
            ))

        # ═══════════════════════════════════════════════════════════
        # 4. Scope completeness check
        # ═══════════════════════════════════════════════════════════
        for scope in ["scope_1_emissions", "scope_2_emissions", "scope_3_emissions"]:
            val = emissions.get(scope)
            if val is None:
                data_gaps.append(f"Missing {scope.replace('_emissions', '').replace('_', ' ')} data")
                flags.append(AuditFlag(
                    code=f"MISSING_{scope.upper()}", severity=Severity.WARNING,
                    message=f"{scope.replace('_', ' ').title()} not available",
                ))
            else:
                known_facts.append(f"{scope.replace('_', ' ').title()}: {val}")

        # ═══════════════════════════════════════════════════════════
        # 5. Industry baseline benchmarking
        # ═══════════════════════════════════════════════════════════
        benchmark_result = self._benchmark_industry(
            company, inference.get("estimated_scope_2_mtco2e", 0), run_id
        )
        if benchmark_result.get("flags"):
            flags.extend(benchmark_result["flags"])

        # ═══════════════════════════════════════════════════════════
        # 6. Source conflict analysis
        # ═══════════════════════════════════════════════════════════
        source_conflicts = context.get("source_conflicts", [])
        if source_conflicts:
            flags.append(AuditFlag(
                code="DATA_SOURCE_CONFLICTS", severity=Severity.WARNING,
                message=f"{len(source_conflicts)} metric value conflict(s) between sources",
                details=f"Conflicts resolved using trust×confidence ranking. "
                        f"Metrics affected: {[c['metric'] for c in source_conflicts]}",
            ))
            await self.emit(MessageType.DATA_CONFLICT, {
                "conflicts": source_conflicts,
            }, correlation_id=run_id)

        # ═══════════════════════════════════════════════════════════
        # 7. Calculate transparency score
        # ═══════════════════════════════════════════════════════════
        transparency = self._calc_transparency(emissions, metrics, context)

        # ═══════════════════════════════════════════════════════════
        # 8. Calculate overall confidence via engine
        # ═══════════════════════════════════════════════════════════
        confidence_result = self.confidence_engine.compute(context)
        confidence = confidence_result.composite_score

        # ═══════════════════════════════════════════════════════════
        # 9. Data completeness
        # ═══════════════════════════════════════════════════════════
        total_fields = 8
        filled = sum(1 for k in ["scope_1", "scope_2", "scope_3", "pue",
                                  "renewable_pct", "energy_usage_gwh"]
                     if k in metrics)
        if context.get("data_centers"):
            filled += 1
        if context.get("weighted_intensity", 436) != 436:
            filled += 1
        data_completeness = (filled / total_fields) * 100

        # ═══════════════════════════════════════════════════════════
        # 10. Greenwashing risk assessment
        # ═══════════════════════════════════════════════════════════
        greenwashing = self._assess_greenwashing(flags, reported_renewable, discrepancy_score)

        if greenwashing == "high":
            await self.emit(MessageType.GREENWASHING_FLAG, {
                "company": company,
                "risk_level": "high",
                "flags": [f.code for f in flags if f.severity == Severity.CRITICAL],
                "discrepancy_pct": discrepancy_score,
            }, correlation_id=run_id)
            self.log_decision(run_id, "greenwashing_high_risk",
                              reasoning=f"Multiple indicators suggest high greenwashing risk: "
                                        f"discrepancy={discrepancy_score:.1f}%, "
                                        f"critical_flags={len([f for f in flags if f.severity == Severity.CRITICAL])}",
                              inputs={"greenwashing_risk": greenwashing})

        # ═══════════════════════════════════════════════════════════
        # 11. YoY trend analysis
        # ═══════════════════════════════════════════════════════════
        yoy = self._get_yoy_trend(company)

        # Store temporal data for this run
        est_scope2 = inference.get("estimated_scope_2_mtco2e")
        if est_scope2:
            self.memory.store_temporal(company, year, "scope_2_estimated",
                                       est_scope2, "MtCO2e", "inference")

        # ═══════════════════════════════════════════════════════════
        # 12. Build audit result
        # ═══════════════════════════════════════════════════════════
        audit = AuditResult(
            company=company, year=year,
            transparency_score=transparency,
            confidence_score=confidence,
            data_completeness=data_completeness,
            discrepancy_score=discrepancy_score,
            reported_vs_estimated=comparison or {},
            flags=flags,
            greenwashing_risk=greenwashing,
            known_facts=known_facts,
            assumptions_made=assumptions_made,
            data_gaps=data_gaps,
            yoy_trend=yoy,
            validation_sources=context.get("parser_sources", []),
        )

        # ═══════════════════════════════════════════════════════════
        # 13. Store and update context
        # ═══════════════════════════════════════════════════════════
        audit_dict = audit.model_dump()
        # Attach confidence engine breakdown
        audit_dict["confidence_breakdown"] = confidence_result.to_dict()
        audit_dict["industry_benchmark"] = benchmark_result.get("benchmark")

        self.memory.store_extracted(run_id, self.name, "audit", audit_dict, confidence=confidence)

        self.log_decision(run_id, "audit_complete",
                          reasoning=f"Transparency: {transparency:.0f}, "
                                    f"Confidence: {confidence:.0f} ({confidence_result.band.value}), "
                                    f"Flags: {len(flags)}, Greenwashing risk: {greenwashing}",
                          inputs={"confidence_band": confidence_result.band.value,
                                  "dimensions": {d.name: round(d.score, 1)
                                                 for d in confidence_result.dimensions}})

        context["audit"] = audit_dict
        context["final_confidence"] = confidence
        context["confidence_band"] = confidence_result.band.value
        context["audit_passed"] = confidence >= settings.MIN_CONFIDENCE_THRESHOLD

        # ═══════════════════════════════════════════════════════════
        # 14. Feedback signals
        # ═══════════════════════════════════════════════════════════
        if confidence < settings.MIN_CONFIDENCE_THRESHOLD:
            # Determine which stage to re-trigger
            failure_stage = self._diagnose_failure(context, confidence_result)
            await self.emit(MessageType.LOW_CONFIDENCE, {
                "confidence": confidence,
                "band": confidence_result.band.value,
                "threshold": settings.MIN_CONFIDENCE_THRESHOLD,
                "flags": [f.code for f in flags],
                "recommended_retry_stage": failure_stage,
            }, correlation_id=run_id)

        if audit.has_critical_issues:
            await self.emit(MessageType.ANOMALY_DETECTED, {
                "critical_flags": [f.model_dump() for f in audit.critical_flags],
                "anomaly_detected": True,
            }, correlation_id=run_id)

        await self.emit(MessageType.AUDIT_RESULT, {
            "confidence": confidence,
            "transparency": transparency,
            "flags_count": len(flags),
            "greenwashing_risk": greenwashing,
        }, correlation_id=run_id)

        self.logger.info("audit_complete", confidence=confidence,
                         transparency=transparency, flags=len(flags),
                         band=confidence_result.band.value)
        return context

    def _calc_transparency(self, emissions, metrics, context):
        """Calculate transparency score based on data disclosure."""
        score = 20  # Base
        if emissions.get("scope_1_emissions") is not None:
            score += 15
        if emissions.get("scope_2_emissions") is not None:
            score += 15
        if emissions.get("scope_3_emissions") is not None:
            score += 15
        if metrics.get("pue"):
            score += 10
        if metrics.get("energy_usage_gwh"):
            score += 10
        if context.get("parser_sources"):
            score += min(15, len(context["parser_sources"]) * 5)
        return min(100, score)

    def _assess_greenwashing(self, flags, renewable_pct, discrepancy):
        """Assess greenwashing risk from multiple signals."""
        risk_score = 0
        if any(f.code == "EMISSIONS_BELOW_BASELINE" for f in flags):
            risk_score += 3
        if renewable_pct >= 100:
            risk_score += 1
        if any(f.code == "RENEWABLE_GRID_MISMATCH" for f in flags):
            risk_score += 2
        if discrepancy > 50:
            risk_score += 3
        elif discrepancy > 30:
            risk_score += 2
        if any(f.code == "EXTREME_DISCREPANCY" for f in flags):
            risk_score += 2
        if risk_score >= 5:
            return "high"
        elif risk_score >= 3:
            return "medium"
        elif risk_score >= 1:
            return "low"
        return "unknown"

    def _benchmark_industry(self, company: str, estimated: float, run_id: str) -> dict:
        """Benchmark against industry_baselines.json."""
        result: dict[str, Any] = {"benchmark": None, "flags": []}

        # Determine industry type
        sector = "hyperscale_tech"  # Default for big tech
        baseline = self._industry_baselines.get(sector)
        if not baseline:
            return result

        scope2_range = baseline.get("scope_2_range_mtco2e", [0, 100])
        pue_range = baseline.get("typical_pue_range", [1.0, 2.0])
        yoy_range = baseline.get("yoy_growth_pct_typical", [0, 30])

        benchmark = {
            "industry_type": sector,
            "description": baseline.get("description", ""),
            "scope_2_range": scope2_range,
            "estimated_mtco2e": round(estimated, 4),
            "position": "within_range",
            "source": baseline.get("source", ""),
        }

        if estimated < scope2_range[0] * 0.5:
            benchmark["position"] = "far_below"
            result["flags"].append(AuditFlag(
                code="BELOW_INDUSTRY_FLOOR", severity=Severity.WARNING,
                message=f"Estimated {estimated:.2f} MtCO2e is far below "
                        f"industry range ({scope2_range[0]}–{scope2_range[1]} MtCO2e)",
                details="May indicate exceptional efficiency or incomplete data",
            ))
        elif estimated < scope2_range[0]:
            benchmark["position"] = "below_range"
        elif estimated > scope2_range[1]:
            benchmark["position"] = "above_range"
            result["flags"].append(AuditFlag(
                code="ABOVE_INDUSTRY_CEILING", severity=Severity.INFO,
                message=f"Estimated {estimated:.2f} MtCO2e exceeds "
                        f"industry range ({scope2_range[0]}–{scope2_range[1]} MtCO2e)",
            ))

        result["benchmark"] = benchmark
        self.log_decision(run_id, "industry_benchmark",
                          reasoning=f"Position: {benchmark['position']} "
                                    f"({estimated:.2f} vs range {scope2_range})")
        return result

    def _diagnose_failure(self, context: dict, confidence_result) -> str:
        """Determine which pipeline stage caused low confidence, for targeted retry."""
        # Find the weakest dimension
        dimensions = {d.name: d.score for d in confidence_result.dimensions}

        if dimensions.get("data_completeness", 100) < 40:
            # Missing data → re-run scout + parser
            return "scout"
        if dimensions.get("source_reliability", 100) < 40:
            # Low trust sources → re-run scout
            return "scout"
        if dimensions.get("consistency", 100) < 40:
            # High discrepancy → re-run inference
            return "inference"
        if dimensions.get("recency", 100) < 40:
            # Stale data → re-run scout
            return "scout"

        # Check per-agent confidence
        agent_scores = {
            "scout": context.get("scout_confidence", 50),
            "parser": context.get("parser_confidence", 50),
            "energy": context.get("energy_confidence", 50),
            "inference": context.get("inference_confidence", 50),
        }
        weakest = min(agent_scores, key=agent_scores.get)
        return weakest

    def _get_yoy_trend(self, company):
        """Get year-over-year trend data."""
        try:
            data = self.memory.get_temporal(company, "scope_2_estimated", years=5)
            if data:
                return {str(d["year"]): d["metric_value"] for d in data}
        except Exception:
            pass
        return None
