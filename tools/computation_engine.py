"""
Computation Engine — implements the carbon estimation formula
and sensitivity/scenario analysis.

Core formula:
  Carbon (tCO2e) = Energy_MWh × Grid_Intensity_tCO2/MWh × (1 - Renewable%)
  Energy_MWh = Compute_Hours × Power_Draw_kW × PUE / 1000
"""

from __future__ import annotations
from dataclasses import dataclass, field
import structlog

logger = structlog.get_logger(__name__)


@dataclass
class EstimationInputs:
    """All inputs needed for carbon estimation."""
    compute_hours: float = 0.0        # Total server hours
    power_draw_kw: float = 0.5        # Average power per server (kW)
    pue: float = 1.2                  # Power Usage Effectiveness
    grid_intensity_gco2_kwh: float = 400.0  # gCO2 per kWh
    renewable_pct: float = 0.0        # 0-100
    energy_gwh: float | None = None   # If known directly, bypasses compute calc


@dataclass
class EstimationResult:
    """Output of a carbon estimation."""
    energy_mwh: float = 0.0
    emissions_tco2e: float = 0.0
    emissions_mtco2e: float = 0.0
    method: str = "formula"
    breakdown: dict = field(default_factory=dict)


class ComputationEngine:
    """Carbon estimation with sensitivity and scenario analysis."""

    def estimate(self, inputs: EstimationInputs) -> EstimationResult:
        """
        Run the core carbon estimation formula.

        If energy_gwh is provided directly, uses it.
        Otherwise computes from compute_hours × power_draw × PUE.
        """
        # Step 1: Calculate energy
        if inputs.energy_gwh is not None and inputs.energy_gwh > 0:
            energy_mwh = inputs.energy_gwh * 1000
            method = "direct_energy"
        else:
            energy_mwh = (inputs.compute_hours * inputs.power_draw_kw * inputs.pue) / 1000
            method = "compute_derived"

        # Step 2: Apply carbon intensity with renewable adjustment
        renewable_adj = 1.0 - (inputs.renewable_pct / 100.0)
        intensity_tco2_mwh = inputs.grid_intensity_gco2_kwh / 1_000_000  # gCO2/kWh → tCO2/MWh = gCO2/kWh / 1000 * 1 = tCO2/MWh
        # Actually: gCO2/kWh = tCO2/(1e6 kWh) = tCO2/(1e3 MWh)
        intensity_tco2_per_mwh = inputs.grid_intensity_gco2_kwh / 1000.0

        emissions_tco2e = energy_mwh * intensity_tco2_per_mwh * renewable_adj

        return EstimationResult(
            energy_mwh=energy_mwh,
            emissions_tco2e=emissions_tco2e,
            emissions_mtco2e=emissions_tco2e / 1_000_000,
            method=method,
            breakdown={
                "energy_mwh": round(energy_mwh, 2),
                "grid_intensity_gco2_kwh": inputs.grid_intensity_gco2_kwh,
                "renewable_adjustment": round(renewable_adj, 4),
                "pue": inputs.pue,
            },
        )

    def sensitivity_analysis(self, base_inputs: EstimationInputs,
                              vary_pct: float = 10.0) -> dict[str, float]:
        """
        Vary each input by ±vary_pct and measure impact on emissions.
        Returns dict of parameter → emissions at +vary_pct.
        """
        base_result = self.estimate(base_inputs)
        base_val = base_result.emissions_mtco2e
        results = {}

        params = [
            ("pue", base_inputs.pue),
            ("grid_intensity", base_inputs.grid_intensity_gco2_kwh),
            ("renewable_pct", base_inputs.renewable_pct),
            ("power_draw_kw", base_inputs.power_draw_kw),
        ]

        for param_name, param_val in params:
            modified = EstimationInputs(
                compute_hours=base_inputs.compute_hours,
                power_draw_kw=base_inputs.power_draw_kw,
                pue=base_inputs.pue,
                grid_intensity_gco2_kwh=base_inputs.grid_intensity_gco2_kwh,
                renewable_pct=base_inputs.renewable_pct,
                energy_gwh=base_inputs.energy_gwh,
            )
            new_val = param_val * (1 + vary_pct / 100.0)
            setattr(modified, param_name if param_name != "grid_intensity" else "grid_intensity_gco2_kwh", new_val)

            mod_result = self.estimate(modified)
            delta_pct = ((mod_result.emissions_mtco2e - base_val) / base_val * 100) if base_val else 0
            results[f"{param_name}_+{vary_pct}%"] = round(delta_pct, 2)

        return results

    def scenario_simulation(self, base_inputs: EstimationInputs,
                             scenarios: list[dict]) -> list[dict]:
        """
        Run multiple what-if scenarios.

        Each scenario: {"name": str, "description": str, "overrides": {param: value}}
        """
        base = self.estimate(base_inputs)
        results = []

        for scenario in scenarios:
            modified = EstimationInputs(
                compute_hours=base_inputs.compute_hours,
                power_draw_kw=base_inputs.power_draw_kw,
                pue=base_inputs.pue,
                grid_intensity_gco2_kwh=base_inputs.grid_intensity_gco2_kwh,
                renewable_pct=base_inputs.renewable_pct,
                energy_gwh=base_inputs.energy_gwh,
            )
            for k, v in scenario.get("overrides", {}).items():
                if hasattr(modified, k):
                    setattr(modified, k, v)

            s_result = self.estimate(modified)
            delta = ((s_result.emissions_mtco2e - base.emissions_mtco2e) / base.emissions_mtco2e * 100) if base.emissions_mtco2e else 0

            results.append({
                "name": scenario.get("name", "unnamed"),
                "description": scenario.get("description", ""),
                "emissions_mtco2e": round(s_result.emissions_mtco2e, 4),
                "delta_pct": round(delta, 2),
            })

        return results
