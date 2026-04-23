"""
Inference Agent — estimates carbon emissions using the core formula.

Responsibilities:
- Apply: Carbon = Energy × Grid_Intensity × (1 - Renewable%)
- Support partial data estimation with cascading fallbacks
- Run sensitivity analysis and scenario simulations
- Self-correction: if emissions unrealistic → trigger recompute
- Temporal tracking: compare YoY emissions
- Label every output with its estimation method
- Emit: EMISSIONS_ESTIMATED (INFERENCE_RESULT)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import structlog

from core.base_agent import BaseAgent
from core.memory import MemoryStore
from core.message_bus import MessageBus, MessageType
from tools.computation_engine import ComputationEngine, EstimationInputs

logger = structlog.get_logger(__name__)

BASELINES_PATH = Path(__file__).resolve().parent.parent / "data" / "seed" / "industry_baselines.json"

# Per-company baselines for sanity checks (MtCO2e)
COMPANY_BASELINES = {
    "Google": {"scope_2_range": (5.0, 25.0), "energy_gwh_range": (15000, 40000)},
    "Microsoft": {"scope_2_range": (4.0, 20.0), "energy_gwh_range": (12000, 35000)},
    "Amazon": {"scope_2_range": (5.0, 30.0), "energy_gwh_range": (20000, 60000)},
    "Meta": {"scope_2_range": (2.0, 15.0), "energy_gwh_range": (8000, 25000)},
    "Apple": {"scope_2_range": (1.0, 10.0), "energy_gwh_range": (3000, 15000)},
}
DEFAULT_BASELINE = {"scope_2_range": (1.0, 50.0), "energy_gwh_range": (1000, 50000)}


class InferenceAgent(BaseAgent):
    """Estimates carbon emissions with full transparency and self-correction."""

    name = "inference"
    description = "Calculates carbon emissions estimates with uncertainty quantification"

    def __init__(self, memory: MemoryStore, bus: MessageBus):
        super().__init__(memory, bus)
        self.engine = ComputationEngine()
        self._industry_baselines = self._load_industry_baselines()

    def _load_industry_baselines(self) -> dict:
        """Load industry baselines from seed data."""
        if BASELINES_PATH.exists():
            with open(BASELINES_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    async def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        company = context["company"]
        year = context["year"]
        run_id = context["run_id"]
        profile = context.get("profile", {})
        metrics = context.get("extracted_metrics", {})

        self.logger.info("inference_started", company=company)

        assumptions = []
        warnings = []

        # 1. Gather inputs with cascading fallback
        pue = self._get_metric(metrics, "pue", profile, "reported_pue", 1.2, assumptions)
        renewable = self._get_metric(metrics, "renewable_pct", profile,
                                     "reported_renewable_pct", 0.0, assumptions)
        grid_intensity = context.get("weighted_intensity", 436.0)

        # Energy: prefer extracted, else estimate from baseline
        energy_gwh = self._get_metric(metrics, "energy_usage_gwh", None, None, None, assumptions)
        if energy_gwh is None:
            baseline = COMPANY_BASELINES.get(company, DEFAULT_BASELINE)
            energy_range = baseline["energy_gwh_range"]
            energy_gwh = sum(energy_range) / 2  # Midpoint
            assumptions.append(
                f"Energy usage estimated as midpoint of industry range: {energy_gwh:.0f} GWh"
            )
            warnings.append("Energy usage not found in reports — using industry baseline estimate")
            self.log_assumption(run_id,
                f"Energy usage estimated at {energy_gwh:.0f} GWh from industry midpoint",
                basis=f"Company baseline range: {energy_range[0]}–{energy_range[1]} GWh",
                impact="±50% uncertainty on Scope 2 estimate")

        self.log_decision(run_id, "inputs_gathered",
                          reasoning=f"PUE={pue}, Renewable={renewable}%, "
                                    f"Grid={grid_intensity} gCO2/kWh, Energy={energy_gwh} GWh",
                          inputs={"pue": pue, "renewable_pct": renewable,
                                  "grid_intensity": grid_intensity, "energy_gwh": energy_gwh})

        # 2. Run core estimation
        inputs = EstimationInputs(
            pue=pue,
            grid_intensity_gco2_kwh=grid_intensity,
            renewable_pct=renewable,
            energy_gwh=energy_gwh,
        )
        result = self.engine.estimate(inputs)

        # 3. Self-correction: sanity check against baselines
        baseline = COMPANY_BASELINES.get(company, DEFAULT_BASELINE)
        scope2_lo, scope2_hi = baseline["scope_2_range"]
        anomaly_flag = None
        recompute_triggered = False

        if result.emissions_mtco2e < scope2_lo * 0.5:
            anomaly_flag = "SUSPICIOUSLY_LOW"
            warnings.append(
                f"Estimated emissions ({result.emissions_mtco2e:.2f} MtCO2e) are "
                f"far below industry baseline ({scope2_lo}-{scope2_hi} MtCO2e)"
            )
            # Self-correction: try recompute with adjusted assumptions
            corrected = self._self_correct(inputs, result, "low", baseline, run_id)
            if corrected:
                result = corrected["result"]
                inputs = corrected["inputs"]
                assumptions.append(corrected["assumption"])
                recompute_triggered = True

        elif result.emissions_mtco2e > scope2_hi * 2:
            anomaly_flag = "SUSPICIOUSLY_HIGH"
            warnings.append(
                f"Estimated emissions ({result.emissions_mtco2e:.2f} MtCO2e) are "
                f"far above industry baseline ({scope2_lo}-{scope2_hi} MtCO2e)"
            )
            corrected = self._self_correct(inputs, result, "high", baseline, run_id)
            if corrected:
                result = corrected["result"]
                inputs = corrected["inputs"]
                assumptions.append(corrected["assumption"])
                recompute_triggered = True

        # 4. Industry baseline benchmark
        industry_benchmark = self._benchmark_against_industry(company, result.emissions_mtco2e)

        # 5. Sensitivity analysis
        sensitivity = self.engine.sensitivity_analysis(inputs, vary_pct=10)

        # 6. Scenario simulations
        scenarios = self.engine.scenario_simulation(inputs, [
            {"name": "No Renewables", "description": "What if 0% renewable energy",
             "overrides": {"renewable_pct": 0}},
            {"name": "100% Renewable", "description": "What if 100% renewable energy",
             "overrides": {"renewable_pct": 100}},
            {"name": "Worst Case PUE", "description": "PUE at 1.6 (industry poor)",
             "overrides": {"pue": 1.6}},
            {"name": "Best Case PUE", "description": "PUE at 1.05 (best in class)",
             "overrides": {"pue": 1.05}},
        ])

        # 7. Calculate confidence
        confidence = self._calc_confidence(metrics, context)

        # 8. Compare with reported emissions
        reported_scope2 = context.get("emissions", {}).get("scope_2_emissions")
        comparison = None
        if reported_scope2 and reported_scope2 > 0:
            discrepancy = abs(result.emissions_mtco2e - reported_scope2) / reported_scope2
            comparison = {
                "reported": reported_scope2,
                "estimated": round(result.emissions_mtco2e, 4),
                "discrepancy_pct": round(discrepancy * 100, 2),
            }

        # 9. Per-region breakdown
        regional = {}
        dc_list = context.get("data_centers", [])
        for dc in dc_list:
            zone = dc.get("region", "UNKNOWN")
            dc_intensity = dc.get("grid_intensity_gco2_kwh", grid_intensity)
            per_dc_energy = energy_gwh / max(len(dc_list), 1)
            dc_inputs = EstimationInputs(
                pue=pue, grid_intensity_gco2_kwh=dc_intensity,
                renewable_pct=renewable, energy_gwh=per_dc_energy,
            )
            dc_result = self.engine.estimate(dc_inputs)
            regional[f"{dc.get('location', zone)}"] = round(dc_result.emissions_mtco2e, 4)

        # 10. Temporal tracking — YoY comparison
        yoy_comparison = self._compare_yoy(company, year, result.emissions_mtco2e, run_id)

        # 11. Store temporal data for future runs
        self.memory.store_temporal(
            company, year, "scope_2_estimated",
            result.emissions_mtco2e, "MtCO2e", "inference_agent"
        )

        # 12. Store and update context
        inference_output = {
            "estimated_scope_2_mtco2e": round(result.emissions_mtco2e, 4),
            "energy_mwh": round(result.energy_mwh, 2),
            "formula_inputs": {
                "energy_gwh": energy_gwh, "pue": pue,
                "grid_intensity_gco2_kwh": grid_intensity,
                "renewable_pct": renewable,
            },
            "sensitivity": sensitivity,
            "scenarios": scenarios,
            "regional_breakdown": regional,
            "comparison_with_reported": comparison,
            "anomaly_flag": anomaly_flag,
            "recompute_triggered": recompute_triggered,
            "industry_benchmark": industry_benchmark,
            "yoy_comparison": yoy_comparison,
            "confidence": confidence,
            "assumptions": assumptions,
            "warnings": warnings,
        }

        self.memory.store_extracted(run_id, self.name, "inference",
                                    inference_output, confidence=confidence)
        for a in assumptions:
            self.log_assumption(run_id, a)

        self.log_decision(run_id, "inference_complete",
                          reasoning=f"Estimated {result.emissions_mtco2e:.4f} MtCO2e "
                                    f"with confidence {confidence:.0f}"
                                    f"{' (self-corrected)' if recompute_triggered else ''}",
                          inputs=inference_output["formula_inputs"])

        context["inference"] = inference_output
        context["inference_confidence"] = confidence
        context["warnings"] = context.get("warnings", []) + warnings
        context["assumptions"] = context.get("assumptions", []) + assumptions

        await self.emit(MessageType.INFERENCE_RESULT, {
            "emissions_mtco2e": result.emissions_mtco2e,
            "confidence": confidence,
            "anomaly": anomaly_flag,
            "recomputed": recompute_triggered,
        }, correlation_id=run_id)

        return context

    def _self_correct(self, inputs: EstimationInputs, result, direction: str,
                      baseline: dict, run_id: str) -> dict | None:
        """
        Self-correction: if emissions are unrealistic, try adjusted parameters.

        Returns corrected result or None if no correction possible.
        """
        scope2_lo, scope2_hi = baseline["scope_2_range"]
        target = (scope2_lo + scope2_hi) / 2  # Midpoint of baseline

        if direction == "low":
            # Maybe renewable % is overcounted — try with reduced renewables
            adjusted_renewable = max(0, inputs.renewable_pct - 30)
            corrected_inputs = EstimationInputs(
                pue=inputs.pue,
                grid_intensity_gco2_kwh=inputs.grid_intensity_gco2_kwh,
                renewable_pct=adjusted_renewable,
                energy_gwh=inputs.energy_gwh,
            )
            corrected_result = self.engine.estimate(corrected_inputs)

            self.log_decision(run_id, "self_correction_low",
                              reasoning=f"Emissions {result.emissions_mtco2e:.4f} MtCO2e below "
                                        f"baseline floor ({scope2_lo}). Adjusted renewable% "
                                        f"from {inputs.renewable_pct} to {adjusted_renewable}",
                              inputs={"original": result.emissions_mtco2e,
                                      "corrected": corrected_result.emissions_mtco2e})

            return {
                "result": corrected_result,
                "inputs": corrected_inputs,
                "assumption": f"Self-correction: reduced renewable% from {inputs.renewable_pct} "
                              f"to {adjusted_renewable} (emissions were below baseline)",
            }

        elif direction == "high":
            # Maybe PUE or energy is overcounted
            adjusted_energy = inputs.energy_gwh * 0.7 if inputs.energy_gwh else None
            corrected_inputs = EstimationInputs(
                pue=min(inputs.pue, 1.3),
                grid_intensity_gco2_kwh=inputs.grid_intensity_gco2_kwh,
                renewable_pct=inputs.renewable_pct,
                energy_gwh=adjusted_energy,
            )
            corrected_result = self.engine.estimate(corrected_inputs)

            self.log_decision(run_id, "self_correction_high",
                              reasoning=f"Emissions {result.emissions_mtco2e:.4f} MtCO2e above "
                                        f"2× baseline ceiling ({scope2_hi * 2}). Adjusted energy "
                                        f"and PUE downward",
                              inputs={"original": result.emissions_mtco2e,
                                      "corrected": corrected_result.emissions_mtco2e})

            return {
                "result": corrected_result,
                "inputs": corrected_inputs,
                "assumption": f"Self-correction: reduced energy/PUE (emissions were above baseline)",
            }

        return None

    def _benchmark_against_industry(self, company: str, estimated: float) -> dict:
        """Benchmark estimated emissions against industry baselines from seed data."""
        # Try company-specific baseline first
        baseline = COMPANY_BASELINES.get(company, DEFAULT_BASELINE)
        scope2_lo, scope2_hi = baseline["scope_2_range"]

        # Also check industry baselines from seed file
        industry_type = "hyperscale_tech"  # Default for big tech
        industry = self._industry_baselines.get(industry_type, {})
        ind_range = industry.get("scope_2_range_mtco2e", [scope2_lo, scope2_hi])

        if estimated < ind_range[0]:
            position = "below_range"
        elif estimated > ind_range[1]:
            position = "above_range"
        else:
            position = "within_range"

        return {
            "industry_type": industry_type,
            "industry_range_mtco2e": ind_range,
            "estimated_mtco2e": round(estimated, 4),
            "position": position,
            "percentile_approx": min(100, max(0, int(
                (estimated - ind_range[0]) / max(ind_range[1] - ind_range[0], 0.1) * 100
            ))),
        }

    def _compare_yoy(self, company: str, year: int, current: float,
                     run_id: str) -> dict | None:
        """Compare current estimate with previous years for YoY trends."""
        try:
            historical = self.memory.get_temporal(company, "scope_2_estimated", years=5)
            if not historical:
                return None

            trend = {}
            for entry in historical:
                trend[str(entry["year"])] = entry["metric_value"]

            # Calculate growth rates
            sorted_years = sorted(trend.keys())
            growth_rates = []
            for i in range(1, len(sorted_years)):
                prev_val = trend[sorted_years[i - 1]]
                curr_val = trend[sorted_years[i]]
                if prev_val > 0:
                    growth = ((curr_val - prev_val) / prev_val) * 100
                    growth_rates.append(round(growth, 1))

            result = {
                "historical": trend,
                "current_estimate": round(current, 4),
                "yoy_growth_rates": growth_rates,
                "avg_growth_pct": round(sum(growth_rates) / len(growth_rates), 1) if growth_rates else None,
            }

            # Flag unrealistic changes
            if growth_rates and abs(growth_rates[-1]) > 50:
                self.log_decision(run_id, "yoy_anomaly_detected",
                                  reasoning=f"YoY change of {growth_rates[-1]:.1f}% is unusually large",
                                  inputs=result)

            return result

        except Exception:
            return None

    def _get_metric(self, metrics, key, profile, profile_key, default, assumptions):
        """Extract a metric with cascading fallback."""
        if key in metrics:
            return metrics[key]["value"]
        if profile and isinstance(profile, dict) and profile_key and profile.get(profile_key):
            assumptions.append(f"{key} from company profile: {profile[profile_key]}")
            return profile[profile_key]
        if default is not None:
            assumptions.append(f"{key} assumed as default: {default}")
        return default

    def _calc_confidence(self, metrics, context):
        """Compute inference confidence from data quality signals."""
        score = 30  # Base
        if metrics.get("energy_usage_gwh"):
            score += 20
        if metrics.get("pue"):
            score += 10
        if metrics.get("renewable_pct"):
            score += 10
        if context.get("data_centers"):
            score += 10
        if context.get("weighted_intensity", 436) != 436:
            score += 10
        if context.get("emissions", {}).get("scope_2_emissions"):
            score += 10
        return min(95, score)
