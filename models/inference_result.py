"""Inference result model — captures formula inputs and outputs."""

from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, Field


class FormulaInputs(BaseModel):
    """Inputs to the carbon estimation formula."""
    compute_hours: Optional[float] = None
    power_draw_kw: Optional[float] = None
    pue: float = 1.2
    grid_intensity_gco2_kwh: Optional[float] = None
    renewable_percentage: float = 0.0

    # Source tracking for each input
    compute_hours_source: str = "assumed"
    power_draw_source: str = "assumed"
    pue_source: str = "assumed"
    grid_intensity_source: str = "assumed"
    renewable_source: str = "assumed"

    @property
    def completeness(self) -> float:
        """Fraction of inputs that are non-assumed (0.0 to 1.0)."""
        sources = [self.compute_hours_source, self.power_draw_source,
                   self.pue_source, self.grid_intensity_source, self.renewable_source]
        non_assumed = sum(1 for s in sources if s != "assumed")
        return non_assumed / len(sources)


class ScenarioResult(BaseModel):
    """Result of a single scenario simulation."""
    scenario_name: str
    description: str
    adjusted_inputs: dict
    estimated_emissions_mtco2e: float
    delta_from_baseline_pct: float


class InferenceResult(BaseModel):
    """Output of the Inference Agent."""
    company: str
    year: int

    # Core estimation
    estimated_scope_2_mtco2e: Optional[float] = None
    formula_inputs: FormulaInputs = Field(default_factory=FormulaInputs)
    formula_used: str = "Carbon = Compute_Hours × Power_Draw × PUE × Grid_Intensity × (1 - Renewable%)"

    # Sensitivity analysis
    sensitivity: dict[str, float] = Field(default_factory=dict)
    # e.g., {"pue_+10%": 13.2, "grid_intensity_+20%": 14.8}

    # Scenario simulations
    scenarios: list[ScenarioResult] = Field(default_factory=list)

    # Quality metrics
    confidence_score: float = 0.0
    data_completeness: float = 0.0  # 0.0 to 1.0
    assumptions: list[str] = Field(default_factory=list)
    missing_data: list[str] = Field(default_factory=list)

    # Per-region breakdown
    regional_breakdown: dict[str, float] = Field(default_factory=dict)
