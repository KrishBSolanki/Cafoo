"""
Carbon Intensity API Tool — fetches grid carbon intensity data.

Uses Electricity Maps API when available, falls back to static
lookup from data/seed/grid_regions.json.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import httpx
import structlog

from config.settings import settings
from core.exceptions import ToolExecutionError

logger = structlog.get_logger(__name__)

SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "seed" / "grid_regions.json"


@dataclass
class IntensityResult:
    """Result from a carbon intensity lookup."""
    zone: str
    intensity: float  # gCO2/kWh
    source: str
    year: int | None = None
    fossil_pct: float | None = None


class CarbonIntensityTool:
    """Fetch grid carbon intensity for a given zone."""

    def __init__(self):
        self.api_key = settings.ELECTRICITY_MAPS_API_KEY
        self._static_data: dict | None = None

    async def get_intensity(self, zone: str) -> IntensityResult:
        """
        Get carbon intensity for a grid zone.

        Priority: Electricity Maps API → static seed data → global fallback.
        """
        if self.api_key:
            try:
                return await self._api_lookup(zone)
            except Exception as e:
                logger.warning("api_lookup_failed", zone=zone, error=str(e))

        return self._static_lookup(zone)

    async def _api_lookup(self, zone: str) -> IntensityResult:
        """Fetch real-time intensity from Electricity Maps."""
        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT) as client:
            try:
                resp = await client.get(
                    f"https://api.electricitymap.org/v3/carbon-intensity/latest",
                    params={"zone": zone},
                    headers={"auth-token": self.api_key},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    return IntensityResult(
                        zone=zone,
                        intensity=data.get("carbonIntensity", 436),
                        source="electricity_maps_api",
                        fossil_pct=data.get("fossilFuelPercentage"),
                    )
                raise ToolExecutionError(
                    f"API returned {resp.status_code}", tool_name="carbon_intensity"
                )
            except httpx.HTTPError as e:
                raise ToolExecutionError(str(e), tool_name="carbon_intensity")

    def _static_lookup(self, zone: str) -> IntensityResult:
        """Look up from seed grid_regions.json."""
        if self._static_data is None:
            if SEED_PATH.exists():
                with open(SEED_PATH, "r", encoding="utf-8") as f:
                    self._static_data = json.load(f)
            else:
                self._static_data = {}

        if zone in self._static_data:
            entry = self._static_data[zone]
            return IntensityResult(
                zone=zone,
                intensity=entry["gco2_kwh"],
                source=f"static_seed ({entry.get('source', 'unknown')})",
            )

        # Global fallback
        fallback = self._static_data.get("GLOBAL", {"gco2_kwh": 436})
        logger.warning("zone_not_in_seed", zone=zone, using="GLOBAL")
        return IntensityResult(
            zone="GLOBAL",
            intensity=fallback["gco2_kwh"],
            source="static_seed (global fallback)",
        )
