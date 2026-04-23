"""
Geolocation Tool — maps data center locations to grid regions.

Converts human-readable locations (e.g. "Council Bluffs, Iowa, US")
to grid zone identifiers used by carbon intensity APIs.
"""

from __future__ import annotations
from typing import Optional
import structlog

logger = structlog.get_logger(__name__)

# Mapping of US states to grid regions (simplified EPA eGRID subregions)
US_STATE_TO_GRID: dict[str, str] = {
    "Iowa": "US-MISO", "Oregon": "US-WECC", "North Carolina": "US-SERC",
    "Virginia": "US-PJM", "California": "US-WECC", "Texas": "US-ERCOT",
    "Washington": "US-WECC", "Ohio": "US-PJM", "Nebraska": "US-SPP",
    "Georgia": "US-SERC", "Oklahoma": "US-SPP", "South Carolina": "US-SERC",
    "Arizona": "US-WECC", "Nevada": "US-WECC", "New York": "US-PJM",
    "Illinois": "US-MISO", "Tennessee": "US-SERC", "Indiana": "US-MISO",
}

# Known city/location → grid zone overrides
LOCATION_OVERRIDES: dict[str, str] = {
    "council bluffs": "US-MISO", "the dalles": "US-WECC",
    "lenoir": "US-SERC", "quincy": "US-WECC", "san antonio": "US-ERCOT",
    "boydton": "US-PJM", "ashburn": "US-PJM", "prineville": "US-WECC",
    "forest city": "US-SERC", "fort worth": "US-ERCOT",
    "papillion": "US-SPP", "new albany": "US-PJM", "mesa": "US-WECC",
    "maiden": "US-SERC", "reno": "US-WECC", "columbus": "US-PJM",
    "portland": "US-WECC",
}

# Country → grid zone (for non-US)
COUNTRY_ZONES: dict[str, str] = {
    "Finland": "FI", "Belgium": "BE", "Netherlands": "NL",
    "Ireland": "IE", "Sweden": "SE", "Germany": "DE",
    "Denmark": "DK", "France": "FR", "United Kingdom": "GB",
    "Norway": "NO", "Poland": "PL", "Taiwan": "TW",
    "Singapore": "SG", "Japan": "JP", "South Korea": "KR",
    "India": "IN", "China": "CN", "Australia": "AU",
    "Brazil": "BR", "South Africa": "ZA", "Canada": "CA",
}


class GeolocationTool:
    """Map data center locations to grid regions."""

    def resolve(self, location: str) -> dict:
        """
        Resolve a location string to a grid zone.

        Returns dict with: zone, country_code, confidence, method
        """
        loc_lower = location.lower().strip()

        # 1. Check direct city overrides
        for city, zone in LOCATION_OVERRIDES.items():
            if city in loc_lower:
                country = "US"
                return {
                    "zone": zone, "country_code": country,
                    "confidence": 0.9, "method": "city_override",
                    "original": location,
                }

        # 2. Check US state mapping
        for state, zone in US_STATE_TO_GRID.items():
            if state.lower() in loc_lower:
                return {
                    "zone": zone, "country_code": "US",
                    "confidence": 0.85, "method": "state_mapping",
                    "original": location,
                }

        # 3. Check country mapping
        for country, zone in COUNTRY_ZONES.items():
            if country.lower() in loc_lower:
                return {
                    "zone": zone, "country_code": zone,
                    "confidence": 0.8, "method": "country_mapping",
                    "original": location,
                }

        # 4. Check if location ends with known country code
        parts = [p.strip() for p in location.split(",")]
        if parts:
            last = parts[-1].upper().strip()
            if last in COUNTRY_ZONES.values():
                return {
                    "zone": last, "country_code": last,
                    "confidence": 0.7, "method": "country_code_suffix",
                    "original": location,
                }

        # 5. Fallback to global average
        logger.warning("location_unresolved", location=location)
        return {
            "zone": "GLOBAL", "country_code": "UNKNOWN",
            "confidence": 0.3, "method": "global_fallback",
            "original": location,
        }

    def resolve_batch(self, locations: list[str]) -> list[dict]:
        """Resolve multiple locations."""
        return [self.resolve(loc) for loc in locations]
