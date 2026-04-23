"""
Energy Intelligence Agent — maps data centers to grid regions
and fetches carbon intensity data.

Responsibilities:
- Map data center locations → grid regions using geolocation tool
- Fetch carbon intensity (real-time + static from grid_regions.json)
- Handle missing region data via fallback inference
- Estimate energy distribution across regions
- Log all decisions and assumptions
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import structlog

from core.base_agent import BaseAgent
from core.memory import MemoryStore
from core.message_bus import MessageBus, MessageType
from tools.carbon_intensity_api import CarbonIntensityTool
from tools.geolocation import GeolocationTool
from models.datacenter import DataCenter

logger = structlog.get_logger(__name__)

GRID_REGIONS_PATH = Path(__file__).resolve().parent.parent / "data" / "seed" / "grid_regions.json"


class EnergyIntelligenceAgent(BaseAgent):
    """Enriches data centers with grid carbon intensity data."""

    name = "energy"
    description = "Maps data centers to grid regions and fetches carbon intensity"

    def __init__(self, memory: MemoryStore, bus: MessageBus):
        super().__init__(memory, bus)
        self.intensity_tool = CarbonIntensityTool()
        self.geo_tool = GeolocationTool()
        self._grid_data = self._load_grid_regions()

    def _load_grid_regions(self) -> dict:
        """Load grid regions from seed data."""
        if GRID_REGIONS_PATH.exists():
            with open(GRID_REGIONS_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    async def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        company = context["company"]
        year = context["year"]
        run_id = context["run_id"]
        profile = context.get("profile", {})

        self.logger.info("energy_analysis_started", company=company)

        # 1. Get data center locations
        locations = []
        if isinstance(profile, dict):
            locations = profile.get("known_data_center_regions", [])

        if not locations:
            self.log_assumption(run_id,
                "No data center locations known — using global average",
                basis="Company profile has no location data",
                impact="High uncertainty in regional carbon intensity — ±40% on Scope 2")
            self.log_decision(run_id, "global_fallback_intensity",
                              reasoning="No DC locations available; applying global average 436 gCO2/kWh",
                              inputs={"fallback_intensity": 436})
            context["data_centers"] = []
            context["weighted_intensity"] = 436.0  # Global average
            context["energy_confidence"] = 20
            context["assumptions"] = context.get("assumptions", []) + [
                "No data center locations — using global average grid intensity"
            ]
            return context

        # 2. Resolve locations to grid zones
        geo_results = self.geo_tool.resolve_batch(locations)

        # 3. Fetch carbon intensity for each zone
        data_centers: list[dict] = []
        intensities: list[float] = []
        zones_seen: set[str] = set()
        fallback_count = 0

        reported_pue = profile.get("reported_pue", 1.2) if isinstance(profile, dict) else 1.2
        reported_renewable = profile.get("reported_renewable_pct", 0) if isinstance(profile, dict) else 0

        for i, geo in enumerate(geo_results):
            zone = geo["zone"]
            intensity_source = "unknown"

            # Try seed data first (grid_regions.json), then API
            if zone in self._grid_data:
                intensity = self._grid_data[zone]["gco2_kwh"]
                intensity_source = f"grid_regions.json ({self._grid_data[zone].get('source', 'seed')})"
                self.log_decision(run_id, f"intensity_from_seed_{zone}",
                                  reasoning=f"Using seed data for zone {zone}: {intensity} gCO2/kWh")
            else:
                try:
                    intensity_result = await self.intensity_tool.get_intensity(zone)
                    intensity = intensity_result.intensity
                    intensity_source = intensity_result.source
                except Exception as e:
                    self.logger.warning("intensity_fetch_failed", zone=zone, error=str(e))
                    # Fallback chain: seed GLOBAL → hardcoded 436
                    global_data = self._grid_data.get("GLOBAL", {"gco2_kwh": 436})
                    intensity = global_data["gco2_kwh"]
                    intensity_source = "global_fallback"
                    fallback_count += 1
                    self.log_assumption(run_id,
                        f"Using global average intensity for zone {zone}",
                        basis=f"API/lookup failed: {e}",
                        impact=f"Could be ±50% off actual intensity for {locations[i]}")

            dc = DataCenter(
                company=company,
                location=locations[i],
                region=zone,
                country_code=geo.get("country_code", ""),
                pue=reported_pue,
                renewable_percentage=reported_renewable,
                grid_intensity_gco2_kwh=intensity,
                grid_intensity_source=intensity_source,
                grid_intensity_year=year,
                data_source=geo.get("method", "unknown"),
                confidence=geo.get("confidence", 0.5) * 100,
            )
            data_centers.append(dc.model_dump())
            if zone not in zones_seen:
                intensities.append(intensity)
                zones_seen.add(zone)

        # 4. Calculate weighted average intensity
        # (equal weight per unique region — improvement: weight by estimated capacity)
        avg_intensity = sum(intensities) / len(intensities) if intensities else 436.0

        # 5. Store results
        self.memory.store_extracted(run_id, self.name, "data_centers",
                                    {"data_centers": data_centers},
                                    confidence=0.7)

        self.log_decision(run_id, "intensity_calculated",
                          reasoning=f"Weighted avg intensity: {avg_intensity:.1f} gCO2/kWh across "
                                    f"{len(zones_seen)} zones ({fallback_count} fallbacks)",
                          inputs={"zones": list(zones_seen), "intensities": intensities,
                                  "fallback_count": fallback_count})

        if len(zones_seen) < len(locations):
            self.log_assumption(run_id,
                f"Some locations resolved to same grid zone — {len(zones_seen)} "
                f"unique zones from {len(locations)} locations",
                impact="May undercount regional variation")

        if fallback_count > 0:
            self.log_assumption(run_id,
                f"{fallback_count} zones used global fallback intensity",
                basis="Zone not found in grid_regions.json or API",
                impact=f"Affects {fallback_count}/{len(locations)} data centers")

        # 6. Update context
        context["data_centers"] = data_centers
        context["weighted_intensity"] = round(avg_intensity, 2)
        context["unique_zones"] = list(zones_seen)
        context["energy_confidence"] = min(90, sum(
            geo.get("confidence", 0.5) for geo in geo_results
        ) / len(geo_results) * 100)

        await self.emit(MessageType.ENERGY_DATA, {
            "zones": list(zones_seen),
            "avg_intensity": avg_intensity,
            "dc_count": len(data_centers),
            "fallbacks": fallback_count,
        }, correlation_id=run_id)

        self.logger.info("energy_analysis_complete",
                         zones=len(zones_seen), avg_intensity=round(avg_intensity, 1))
        return context
