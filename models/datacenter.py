"""Data center model with grid region mapping."""

from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, Field


class DataCenter(BaseModel):
    """Represents a single data center facility."""
    company: str
    location: str  # City, State/Province, Country
    region: str  # Grid region identifier
    country_code: str = ""
    latitude: Optional[float] = None
    longitude: Optional[float] = None

    # Energy metrics
    estimated_energy_gwh: Optional[float] = None  # Annual energy in GWh
    pue: float = Field(default=1.2, ge=1.0, le=3.0)
    renewable_percentage: float = Field(default=0.0, ge=0.0, le=100.0)

    # Grid carbon intensity
    grid_intensity_gco2_kwh: Optional[float] = None  # gCO2/kWh
    grid_intensity_source: Optional[str] = None
    grid_intensity_year: Optional[int] = None

    # Metadata
    data_source: str = "assumed"  # reported | derived | assumed
    confidence: float = 0.0
    notes: Optional[str] = None

    @property
    def effective_intensity(self) -> float:
        """Grid intensity after renewable adjustment."""
        base = self.grid_intensity_gco2_kwh or 400.0  # Global average fallback
        adjustment = 1 - (self.renewable_percentage / 100.0)
        return base * adjustment
