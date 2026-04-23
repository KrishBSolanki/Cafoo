"""Emissions estimate models with scope breakdown."""

from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, Field


class ScopeBreakdown(BaseModel):
    """Breakdown of emissions by scope."""
    scope_1: Optional[float] = None  # Direct emissions
    scope_2: Optional[float] = None  # Purchased energy
    scope_3: Optional[float] = None  # Value chain
    unit: str = "MtCO2e"

    scope_1_method: str = "unknown"  # reported | derived | modeled | assumed
    scope_2_method: str = "unknown"
    scope_3_method: str = "unknown"

    @property
    def total(self) -> float:
        return sum(v or 0.0 for v in [self.scope_1, self.scope_2, self.scope_3])


class EmissionsEstimate(BaseModel):
    """Complete emissions estimate for a company-year pair."""
    company: str
    year: int
    reported: Optional[ScopeBreakdown] = None
    estimated: Optional[ScopeBreakdown] = None
    final: ScopeBreakdown = Field(default_factory=ScopeBreakdown)

    # Uncertainty
    confidence_score: float = Field(default=0.0, ge=0.0, le=100.0)
    uncertainty_range_pct: float = Field(default=50.0, ge=0.0)

    # Attribution
    data_sources: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    missing_data_warnings: list[str] = Field(default_factory=list)

    # Method
    primary_method: str = "unknown"  # reported | derived | modeled | assumed
    methods_used: list[str] = Field(default_factory=list)
