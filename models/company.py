"""Company data models — profile and reported emissions."""

from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, Field


class CompanyProfile(BaseModel):
    """Static company metadata loaded from config/companies.json."""
    name: str
    legal_name: str
    ticker: str
    sector: str
    sustainability_url: Optional[str] = None
    sec_cik: Optional[str] = None
    known_data_center_regions: list[str] = Field(default_factory=list)
    reported_pue: Optional[float] = None
    reported_renewable_pct: Optional[float] = None
    notes: Optional[str] = None


class CompanyEmissions(BaseModel):
    """Reported emissions as extracted from sustainability reports."""
    company_name: str
    reporting_year: int
    scope_1_emissions: Optional[float] = None  # MtCO2e
    scope_2_emissions: Optional[float] = None  # MtCO2e
    scope_3_emissions: Optional[float] = None  # MtCO2e
    total_emissions: Optional[float] = None
    unit: str = "MtCO2e"
    source_url: Optional[str] = None
    source_type: str = "reported"  # reported | derived | assumed
    confidence: float = 0.0
    notes: Optional[str] = None

    @property
    def has_complete_scopes(self) -> bool:
        return all(v is not None for v in [
            self.scope_1_emissions, self.scope_2_emissions, self.scope_3_emissions
        ])

    @property
    def computed_total(self) -> float:
        return sum(v or 0.0 for v in [
            self.scope_1_emissions, self.scope_2_emissions, self.scope_3_emissions
        ])
