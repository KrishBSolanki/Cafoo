"""
Orchestrator — controls the multi-agent pipeline with feedback loops.

Responsibilities:
- Event-driven flow using message_bus
- Pipeline: Scout → Ingestion → Parser → Energy → Inference → Auditor
- FEEDBACK LOOP: IF confidence < threshold OR anomaly_detected
  → re-trigger targeted stages (based on failure diagnosis)
- Maintain RUN STATE: run_id, stage tracking, retries count
- Self-correction: if emissions unrealistic → trigger recompute
- Produce final standardised output report
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

import structlog

from config.settings import settings
from core.memory import MemoryStore
from core.message_bus import MessageBus, MessageType, Message
from core.ingestion_pipeline import IngestionPipeline
from core.normalization_layer import NormalizationLayer
from core.confidence_engine import ConfidenceEngine, ConfidenceBand
from core.exceptions import PipelineRetryExhausted, LowConfidenceError
from agents.scout_agent import ScoutAgent
from agents.parser_agent import ParserAgent
from agents.energy_agent import EnergyIntelligenceAgent
from agents.inference_agent import InferenceAgent
from agents.auditor_agent import AuditorAgent

logger = structlog.get_logger(__name__)


class PipelineStage(str, Enum):
    """Pipeline execution stages."""
    INIT = "init"
    SCOUT = "scout"
    INGESTION = "ingestion"
    PARSER = "parser"
    ENERGY = "energy"
    INFERENCE = "inference"
    AUDITOR = "auditor"
    FEEDBACK = "feedback"
    COMPLETE = "complete"
    FAILED = "failed"


class RunState:
    """Tracks the full state of a single pipeline run."""

    def __init__(self, run_id: str, company: str, year: int):
        self.run_id = run_id
        self.company = company
        self.year = year
        self.stage = PipelineStage.INIT
        self.attempt = 0
        self.max_retries = settings.MAX_PIPELINE_RETRIES
        self.started_at = datetime.now(timezone.utc)
        self.stage_history: list[dict] = []
        self.retry_reasons: list[str] = []
        self.stage_timings: dict[str, float] = {}

        # Feedback signals
        self.retry_requested = False
        self.retry_target_stage: str | None = None
        self.anomaly_detected = False
        self.low_confidence = False
        self.confidence_score: float = 0.0

        # Self-correction tracking
        self.corrections_applied: list[dict] = []
        self.recompute_count: int = 0

    def enter_stage(self, stage: PipelineStage) -> None:
        self.stage = stage
        self.stage_history.append({
            "stage": stage.value,
            "attempt": self.attempt,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

    def record_correction(self, stage: str, reason: str, details: dict) -> None:
        """Record a self-correction event."""
        self.recompute_count += 1
        self.corrections_applied.append({
            "stage": stage,
            "reason": reason,
            "details": details,
            "attempt": self.attempt,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

    @property
    def elapsed_seconds(self) -> float:
        return (datetime.now(timezone.utc) - self.started_at).total_seconds()

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "company": self.company,
            "year": self.year,
            "current_stage": self.stage.value,
            "attempt": self.attempt,
            "max_retries": self.max_retries,
            "started_at": self.started_at.isoformat(),
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "stage_history": self.stage_history,
            "retry_reasons": self.retry_reasons,
            "stage_timings": self.stage_timings,
            "corrections_applied": self.corrections_applied,
            "recompute_count": self.recompute_count,
        }


class Orchestrator:
    """
    Pipeline orchestrator with feedback loops and targeted retry logic.

    Flow:
      Scout → Ingestion → Parser → Energy → Inference → Auditor
                                                          │
      ◄───── TARGETED RETRY if confidence < threshold ───┘
             (re-triggers specific stages based on failure diagnosis)
    """

    def __init__(self):
        self.memory = MemoryStore()
        self.bus = MessageBus()

        # Initialize agents
        self.scout = ScoutAgent(self.memory, self.bus)
        self.parser = ParserAgent(self.memory, self.bus)
        self.energy = EnergyIntelligenceAgent(self.memory, self.bus)
        self.inference = InferenceAgent(self.memory, self.bus)
        self.auditor = AuditorAgent(self.memory, self.bus)

        # Pipeline layers
        self.ingestion = IngestionPipeline(self.memory, self.bus)
        self.normalizer = NormalizationLayer()
        self.confidence_engine = ConfidenceEngine()

        # Agent mapping for targeted retries
        self._agent_map: dict[str, Any] = {
            "scout": self.scout,
            "parser": self.parser,
            "energy": self.energy,
            "inference": self.inference,
            "auditor": self.auditor,
        }

        # Full pipeline sequence
        self._full_sequence = [
            (PipelineStage.SCOUT, self.scout),
            (PipelineStage.INGESTION, None),  # Special handling
            (PipelineStage.PARSER, self.parser),
            (PipelineStage.ENERGY, self.energy),
            (PipelineStage.INFERENCE, self.inference),
            (PipelineStage.AUDITOR, self.auditor),
        ]

        # Active run states
        self._active_runs: dict[str, RunState] = {}

        # Subscribe to feedback events
        self.bus.subscribe(MessageType.LOW_CONFIDENCE, self._on_low_confidence)
        self.bus.subscribe(MessageType.ANOMALY_DETECTED, self._on_anomaly)
        self.bus.subscribe(MessageType.DATA_CONFLICT, self._on_data_conflict)
        self.bus.subscribe(MessageType.GREENWASHING_FLAG, self._on_greenwashing)

    async def run_pipeline(
        self,
        company: str,
        year: int,
        profile: dict | None = None,
        scopes: list[int] | None = None,
    ) -> dict[str, Any]:
        """
        Execute the full analysis pipeline for a company.

        Args:
            company: Company name (e.g., "Google")
            year: Reporting year
            profile: Company profile from config/companies.json
            scopes: Which scopes to analyze (default: [1, 2, 3])

        Returns:
            Complete analysis result dict
        """
        scopes = scopes or [1, 2, 3]
        run_id = self.memory.create_run(company, year)

        # Create run state
        state = RunState(run_id, company, year)
        self._active_runs[run_id] = state

        # Emit pipeline start
        await self.bus.publish(Message(
            type=MessageType.PIPELINE_START,
            source_agent="orchestrator",
            payload={"company": company, "year": year, "run_id": run_id},
            correlation_id=run_id,
        ))

        logger.info("pipeline_started", company=company, year=year,
                     run_id=run_id, scopes=scopes)

        # Build initial context
        context: dict[str, Any] = {
            "company": company,
            "year": year,
            "run_id": run_id,
            "profile": profile or {},
            "scopes": scopes,
            "warnings": [],
            "assumptions": [],
        }

        # ── Main Retry Loop ──────────────────────────────────────
        max_retries = settings.MAX_PIPELINE_RETRIES
        for attempt in range(1, max_retries + 1):
            state.attempt = attempt
            state.retry_requested = False
            state.anomaly_detected = False
            state.low_confidence = False

            logger.info("pipeline_attempt", attempt=attempt, max=max_retries,
                         run_id=run_id)
            attempt_start = time.monotonic()

            try:
                if attempt == 1:
                    # First run: execute full pipeline
                    context = await self._execute_full_pipeline(context, state)
                else:
                    # Retry: execute targeted stages based on failure diagnosis
                    context = await self._execute_targeted_retry(context, state)

                elapsed = time.monotonic() - attempt_start
                state.stage_timings[f"attempt_{attempt}"] = round(elapsed, 2)

                # ── Orchestrator-level confidence validation ──────
                # Double-check confidence via engine (independent of auditor)
                confidence_result = self.confidence_engine.compute(context)
                context["final_confidence"] = confidence_result.composite_score
                context["confidence_band"] = confidence_result.band.value
                context["audit_passed"] = (
                    confidence_result.composite_score >= settings.MIN_CONFIDENCE_THRESHOLD
                )

                # ── Self-correction: unrealistic emissions check ──
                if not context.get("_self_corrected"):
                    correction = self._check_emissions_sanity(context, state)
                    if correction:
                        context.update(correction)
                        # Force re-run from inference if corrected
                        if state.attempt < max_retries:
                            state.retry_requested = True
                            state.retry_target_stage = "inference"
                            context["_self_corrected"] = True
                            state.record_correction(
                                "inference",
                                correction.get("correction_reason", "emissions sanity check"),
                                correction,
                            )

                # Check if audit passed
                if context.get("audit_passed", False):
                    logger.info("pipeline_passed", attempt=attempt,
                                confidence=context.get("final_confidence"),
                                band=context.get("confidence_band"),
                                elapsed_s=f"{elapsed:.1f}")
                    break

                # Check if retry was requested via feedback loop
                if state.retry_requested and attempt < max_retries:
                    reason = (f"Attempt #{attempt}: confidence "
                              f"{context.get('final_confidence', 0):.0f} "
                              f"< threshold {settings.MIN_CONFIDENCE_THRESHOLD}")
                    if state.retry_target_stage:
                        reason += f" (re-targeting: {state.retry_target_stage})"
                    state.retry_reasons.append(reason)

                    logger.warning("pipeline_retry_triggered",
                                   attempt=attempt,
                                   confidence=context.get("final_confidence"),
                                   target_stage=state.retry_target_stage)
                    self.memory.update_run(run_id, retry_count=attempt)
                    context["warnings"].append(reason)
                    continue
                else:
                    # Accept result even if below threshold on final attempt
                    if attempt == max_retries and not context.get("audit_passed"):
                        context["warnings"].append(
                            "Max retries reached — accepting result with current confidence"
                        )
                    break

            except Exception as e:
                logger.error("pipeline_error", attempt=attempt, error=str(e))
                state.enter_stage(PipelineStage.FAILED)
                if attempt == max_retries:
                    self.memory.update_run(run_id, status="failed")
                    # Clean up
                    self._active_runs.pop(run_id, None)
                    raise PipelineRetryExhausted(
                        f"Pipeline failed after {max_retries} attempts: {e}",
                        agent="orchestrator"
                    )
                context["warnings"].append(f"Attempt {attempt} failed: {e}")
                state.retry_reasons.append(f"Exception on attempt {attempt}: {e}")

        # ── Build Final Report ────────────────────────────────────
        state.enter_stage(PipelineStage.COMPLETE)
        final_report = self._build_report(context, run_id, state)

        # Store in memory
        self.memory.update_run(
            run_id,
            status="completed",
            final_confidence=context.get("final_confidence", 0),
            result=final_report,
        )

        # Save to file
        self._save_report(final_report, company, year)

        # Store temporal data for future YoY comparisons
        est_scope2 = context.get("inference", {}).get("estimated_scope_2_mtco2e")
        if est_scope2:
            self.memory.store_temporal(
                company, year, "scope_2_estimated",
                est_scope2, "MtCO2e", "orchestrator_final"
            )

        # Clean up active run
        self._active_runs.pop(run_id, None)

        # Emit pipeline complete
        await self.bus.publish(Message(
            type=MessageType.PIPELINE_COMPLETE,
            source_agent="orchestrator",
            payload={
                "company": company, "year": year,
                "confidence": final_report.get("confidence_score"),
                "attempts": state.attempt,
            },
            correlation_id=run_id,
        ))

        logger.info("pipeline_completed", company=company, year=year,
                     confidence=final_report.get("confidence_score"),
                     attempts=state.attempt)

        return final_report

    async def _execute_full_pipeline(
        self, context: dict, state: RunState
    ) -> dict:
        """Execute the complete pipeline: Scout → Ingestion → Parser → Energy → Inference → Auditor."""

        # Stage 1: Scout
        state.enter_stage(PipelineStage.SCOUT)
        stage_start = time.monotonic()
        context = await self.scout.run(context)
        state.stage_timings["scout"] = round(time.monotonic() - stage_start, 2)

        # Stage 2: Ingestion
        state.enter_stage(PipelineStage.INGESTION)
        stage_start = time.monotonic()
        context = await self.ingestion.ingest(context)
        state.stage_timings["ingestion"] = round(time.monotonic() - stage_start, 2)

        # Stage 3: Parser
        state.enter_stage(PipelineStage.PARSER)
        stage_start = time.monotonic()
        context = await self.parser.run(context)
        state.stage_timings["parser"] = round(time.monotonic() - stage_start, 2)

        # Stage 4: Energy
        state.enter_stage(PipelineStage.ENERGY)
        stage_start = time.monotonic()
        context = await self.energy.run(context)
        state.stage_timings["energy"] = round(time.monotonic() - stage_start, 2)

        # Stage 5: Inference
        state.enter_stage(PipelineStage.INFERENCE)
        stage_start = time.monotonic()
        context = await self.inference.run(context)
        state.stage_timings["inference"] = round(time.monotonic() - stage_start, 2)

        # Stage 6: Auditor
        state.enter_stage(PipelineStage.AUDITOR)
        stage_start = time.monotonic()
        context = await self.auditor.run(context)
        state.stage_timings["auditor"] = round(time.monotonic() - stage_start, 2)

        return context

    async def _execute_targeted_retry(
        self, context: dict, state: RunState
    ) -> dict:
        """
        Execute a targeted retry based on failure diagnosis.

        Instead of re-running the entire pipeline, only re-run the
        stages from the diagnosed failure point onwards.
        """
        state.enter_stage(PipelineStage.FEEDBACK)
        target = state.retry_target_stage or "scout"

        logger.info("targeted_retry", target_stage=target,
                     attempt=state.attempt, run_id=state.run_id)

        # Build retry sequence based on target stage
        stage_order = ["scout", "ingestion", "parser", "energy", "inference", "auditor"]
        start_idx = 0
        try:
            start_idx = stage_order.index(target)
        except ValueError:
            start_idx = 0  # Fall back to full re-run

        # Log the retry decision
        self.memory.log_decision(
            state.run_id, "orchestrator",
            f"targeted_retry_from_{target}",
            reasoning=f"Re-running pipeline from '{target}' stage onwards "
                      f"(attempt {state.attempt}/{state.max_retries}). "
                      f"Previous confidence: {state.confidence_score:.0f}",
            inputs={
                "target_stage": target,
                "retry_reasons": state.retry_reasons[-1:],
                "anomaly_detected": state.anomaly_detected,
                "low_confidence": state.low_confidence,
            },
        )

        # Execute from target stage onwards
        for stage_name in stage_order[start_idx:]:
            stage_enum = PipelineStage(stage_name)
            state.enter_stage(stage_enum)
            stage_start = time.monotonic()

            if stage_name == "ingestion":
                context = await self.ingestion.ingest(context)
            elif stage_name in self._agent_map:
                agent = self._agent_map[stage_name]
                context = await agent.run(context)

            state.stage_timings[f"{stage_name}_retry_{state.attempt}"] = (
                round(time.monotonic() - stage_start, 2)
            )

        return context

    def _check_emissions_sanity(self, context: dict, state: RunState) -> dict | None:
        """
        Orchestrator-level self-correction: check if final emissions
        are within a plausible range. If not, flag for recompute.
        """
        inference = context.get("inference", {})
        estimated = inference.get("estimated_scope_2_mtco2e", 0)

        if estimated <= 0:
            return None

        # Check against extreme bounds (any company emitting > 500 MtCO2e
        # or < 0.0001 MtCO2e from data centers is almost certainly wrong)
        if estimated > 500:
            logger.warning("emissions_sanity_fail_high", estimated=estimated)
            return {
                "correction_reason": f"Estimated {estimated:.2f} MtCO2e exceeds plausible maximum (500)",
                "warnings": context.get("warnings", []) + [
                    f"Self-correction: {estimated:.2f} MtCO2e is implausibly high"
                ],
            }

        if estimated < 0.0001:
            logger.warning("emissions_sanity_fail_low", estimated=estimated)
            return {
                "correction_reason": f"Estimated {estimated:.6f} MtCO2e is implausibly low",
                "warnings": context.get("warnings", []) + [
                    f"Self-correction: {estimated:.6f} MtCO2e is implausibly low"
                ],
            }

        return None

    def _build_report(self, context: dict, run_id: str, state: RunState) -> dict:
        """Build the final structured JSON report with standardised output."""
        inference = context.get("inference", {})
        audit = context.get("audit", {})
        emissions = context.get("emissions", {})

        return {
            "meta": {
                "run_id": run_id,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "pipeline_version": "2.0.0",
                "attempts": state.attempt,
                "stage_timings": state.stage_timings,
                "retry_reasons": state.retry_reasons,
                "corrections_applied": state.corrections_applied,
                "recompute_count": state.recompute_count,
            },
            # ── Standardised Output (Phase 7) ─────────────────────
            "company": context["company"],
            "year": context["year"],
            "emissions": {
                "scope_1_reported": emissions.get("scope_1_emissions"),
                "scope_2_reported": emissions.get("scope_2_emissions"),
                "scope_3_reported": emissions.get("scope_3_emissions"),
                "scope_2_estimated": inference.get("estimated_scope_2_mtco2e"),
                "unit": "MtCO2e",
            },
            "method": inference.get("formula_inputs", {}),
            "formula": "Carbon = Energy_MWh × Grid_Intensity × (1 - Renewable%)",
            "confidence_score": context.get("final_confidence", 0),
            "confidence_band": context.get("confidence_band", "LOW"),
            "confidence_breakdown": audit.get("confidence_breakdown", {}),
            "transparency_score": audit.get("transparency_score", 0),
            "data_completeness": audit.get("data_completeness", 0),
            "greenwashing_risk": audit.get("greenwashing_risk", "unknown"),
            "assumptions": context.get("assumptions", []),
            "audit_flags": [
                {"code": f.get("code"), "severity": f.get("severity"),
                 "message": f.get("message")}
                for f in audit.get("flags", [])
            ],
            "data_sources": context.get("parser_sources", []),
            # ── Extended Analysis ─────────────────────────────────
            "sensitivity": inference.get("sensitivity", {}),
            "scenarios": inference.get("scenarios", []),
            "regional_breakdown": inference.get("regional_breakdown", {}),
            "industry_benchmark": audit.get("industry_benchmark", {}),
            "known_vs_assumed": {
                "known_facts": audit.get("known_facts", []),
                "assumptions": audit.get("assumptions_made", []),
                "data_gaps": audit.get("data_gaps", []),
            },
            "yoy_trend": audit.get("yoy_trend"),
            "source_conflicts": context.get("source_conflicts", []),
            "normalization_log": context.get("normalization_log", []),
            "warnings": context.get("warnings", []),
        }

    def _save_report(self, report: dict, company: str, year: int) -> None:
        """Save report to data/reports/."""
        reports_dir = settings.PROJECT_ROOT / "data" / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)

        filename = f"{company.lower().replace(' ', '_')}_{year}_report.json"
        filepath = reports_dir / filename

        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)

        logger.info("report_saved", path=str(filepath))

    async def run_batch(self, companies: list[dict], year: int) -> list[dict]:
        """Run pipeline for multiple companies."""
        results = []
        for company_config in companies:
            try:
                result = await self.run_pipeline(
                    company=company_config["name"],
                    year=year,
                    profile=company_config,
                )
                results.append(result)
            except Exception as e:
                logger.error("batch_company_failed",
                             company=company_config["name"], error=str(e))
                results.append({
                    "company": company_config["name"],
                    "year": year,
                    "status": "failed",
                    "error": str(e),
                })
        return results

    # ── Run Status API ─────────────────────────────────────────

    def get_active_runs(self) -> list[dict]:
        """Get status of all active pipeline runs."""
        return [state.to_dict() for state in self._active_runs.values()]

    def get_run_state(self, run_id: str) -> dict | None:
        """Get status of a specific run."""
        state = self._active_runs.get(run_id)
        return state.to_dict() if state else None

    # ── Feedback Loop Handlers ─────────────────────────────────

    async def _on_low_confidence(self, message: Message) -> None:
        """Handle low confidence feedback from Auditor — triggers targeted retry."""
        run_id = message.correlation_id
        confidence = message.payload.get("confidence", 0)
        target_stage = message.payload.get("recommended_retry_stage", "scout")

        logger.warning("low_confidence_feedback",
                       confidence=confidence,
                       target_stage=target_stage,
                       run_id=run_id)

        if run_id and run_id in self._active_runs:
            state = self._active_runs[run_id]
            state.retry_requested = True
            state.low_confidence = True
            state.confidence_score = confidence
            state.retry_target_stage = target_stage

    async def _on_anomaly(self, message: Message) -> None:
        """Handle anomaly detection from Auditor — may trigger retry."""
        run_id = message.correlation_id
        critical_flags = message.payload.get("critical_flags", [])

        logger.warning("anomaly_feedback",
                       flags=len(critical_flags),
                       run_id=run_id)

        if run_id and run_id in self._active_runs:
            state = self._active_runs[run_id]
            state.retry_requested = True
            state.anomaly_detected = True
            # Anomalies often need inference re-run
            if not state.retry_target_stage:
                state.retry_target_stage = "inference"

    async def _on_data_conflict(self, message: Message) -> None:
        """Handle data source conflict — logged for audit trail."""
        run_id = message.correlation_id
        conflicts = message.payload.get("conflicts", [])

        logger.info("data_conflict_received",
                    conflicts=len(conflicts),
                    run_id=run_id)

        # Log the conflict resolution decision
        if run_id:
            self.memory.log_decision(
                run_id, "orchestrator", "data_conflict_acknowledged",
                reasoning=f"{len(conflicts)} source conflict(s) detected and resolved by trust ranking",
                inputs={"conflict_count": len(conflicts)},
            )

    async def _on_greenwashing(self, message: Message) -> None:
        """Handle greenwashing flag — may trigger deeper investigation."""
        run_id = message.correlation_id
        risk = message.payload.get("risk_level", "unknown")

        logger.warning("greenwashing_flag_received",
                       risk=risk, run_id=run_id)

        # High greenwashing risk triggers re-investigation via scout
        if risk == "high" and run_id and run_id in self._active_runs:
            state = self._active_runs[run_id]
            if not state.retry_requested:
                state.retry_requested = True
                state.retry_target_stage = "scout"

                self.memory.log_decision(
                    run_id, "orchestrator", "greenwashing_reinvestigation",
                    reasoning=f"High greenwashing risk detected — re-triggering scout "
                              f"for deeper source investigation",
                    inputs={"risk_level": risk},
                )
