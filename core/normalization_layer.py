"""
Normalization Layer — standardizes units, formats, and value ranges.

Responsibilities:
- Convert all emission values to a canonical unit (MtCO2e)
- Normalize energy values to GWh
- Validate ranges against plausible bounds
- Detect and flag unit inconsistencies
- Provide conversion utilities used by Parser and Inference agents
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


# ── Unit Conversion Tables ────────────────────────────────────────

EMISSION_CONVERSIONS: dict[str, float] = {
    # Key → multiplier to convert to MtCO2e
    "mtco2e": 1.0,
    "mt co2e": 1.0,
    "million metric tons co2e": 1.0,
    "million tonnes co2e": 1.0,
    "ktco2e": 0.001,
    "kt co2e": 0.001,
    "kilotonnes co2e": 0.001,
    "tco2e": 1e-6,
    "t co2e": 1e-6,
    "tonnes co2e": 1e-6,
    "metric tons co2e": 1e-6,
    "metric tons": 1e-6,
    "metric tonnes": 1e-6,
    "tonnes": 1e-6,
    "tons": 1e-6,
    "kgco2e": 1e-9,
    "kg co2e": 1e-9,
    "gco2e": 1e-12,
    "g co2e": 1e-12,
}

ENERGY_CONVERSIONS: dict[str, float] = {
    # Key → multiplier to convert to GWh
    "gwh": 1.0,
    "gw·h": 1.0,
    "twh": 1000.0,
    "mwh": 0.001,
    "kwh": 1e-6,
    "pj": 277.778,        # Petajoule to GWh
    "tj": 0.277778,       # Terajoule to GWh
    "gj": 0.000277778,    # Gigajoule to GWh
    "mmbtu": 0.000293071, # MMBTU to GWh
}

INTENSITY_CONVERSIONS: dict[str, float] = {
    # Key → multiplier to convert to gCO2/kWh
    "gco2/kwh": 1.0,
    "gco2_kwh": 1.0,
    "kgco2/mwh": 1.0,       # Numerically equivalent
    "kgco2/kwh": 1000.0,
    "tco2/mwh": 1e6,
    "tco2/gwh": 1000.0,
    "lbco2/mwh": 453.592,   # lbs to grams
}

# Plausible ranges for sanity checks
PLAUSIBLE_RANGES: dict[str, tuple[float, float]] = {
    "scope_1_mtco2e": (0.0, 200.0),
    "scope_2_mtco2e": (0.0, 200.0),
    "scope_3_mtco2e": (0.0, 1000.0),
    "total_emissions_mtco2e": (0.0, 1200.0),
    "energy_gwh": (0.0, 500_000.0),
    "pue": (1.0, 3.0),
    "renewable_pct": (0.0, 100.0),
    "grid_intensity_gco2_kwh": (0.0, 1500.0),
}


@dataclass
class NormalizationResult:
    """Result of normalizing a value."""
    original_value: float
    original_unit: str
    normalized_value: float
    canonical_unit: str
    conversion_factor: float
    in_range: bool
    warning: str | None = None


@dataclass
class NormalizedDataset:
    """A fully normalized dataset ready for inference."""
    emissions: dict[str, NormalizationResult] = field(default_factory=dict)
    energy: dict[str, NormalizationResult] = field(default_factory=dict)
    intensity: dict[str, NormalizationResult] = field(default_factory=dict)
    other: dict[str, NormalizationResult] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    corrections: list[dict] = field(default_factory=list)


class NormalizationLayer:
    """
    Standardizes all pipeline data to canonical units.

    Canonical units:
      - Emissions → MtCO2e (million tonnes CO2 equivalent)
      - Energy    → GWh (gigawatt-hours)
      - Intensity → gCO2/kWh (grams CO2 per kilowatt-hour)
      - PUE       → dimensionless ratio (1.0 – 3.0)
      - Renewable → percentage (0 – 100)
    """

    def normalize_emissions(
        self, value: float, unit: str
    ) -> NormalizationResult:
        """Convert an emissions value to MtCO2e."""
        return self._normalize(value, unit, EMISSION_CONVERSIONS, "MtCO2e",
                                "scope_2_mtco2e")

    def normalize_energy(
        self, value: float, unit: str
    ) -> NormalizationResult:
        """Convert an energy value to GWh."""
        return self._normalize(value, unit, ENERGY_CONVERSIONS, "GWh",
                                "energy_gwh")

    def normalize_intensity(
        self, value: float, unit: str
    ) -> NormalizationResult:
        """Convert a carbon intensity value to gCO2/kWh."""
        return self._normalize(value, unit, INTENSITY_CONVERSIONS, "gCO2/kWh",
                                "grid_intensity_gco2_kwh")

    def normalize_context(
        self, context: dict[str, Any]
    ) -> dict[str, Any]:
        """
        Normalize all data within a pipeline context in-place.

        Scans extracted_metrics and emissions for values that need
        unit normalization, applies conversions, and records warnings.

        Args:
            context: Pipeline context dict.

        Returns:
            Updated context with normalized values and normalization log.
        """
        metrics = context.get("extracted_metrics", {})
        emissions = context.get("emissions", {})
        normalization_log: list[dict] = []

        # Normalize emission metrics
        for key in ["scope_1", "scope_2", "scope_3", "total_emissions"]:
            if key in metrics and isinstance(metrics[key], dict):
                m = metrics[key]
                unit = m.get("unit", "").strip()
                val = m.get("value", 0)
                if unit and val:
                    result = self.normalize_emissions(val, unit)
                    if result.conversion_factor != 1.0:
                        normalization_log.append({
                            "field": key,
                            "original": f"{val} {unit}",
                            "normalized": f"{result.normalized_value} {result.canonical_unit}",
                            "factor": result.conversion_factor,
                        })
                        metrics[key]["value"] = result.normalized_value
                        metrics[key]["unit"] = result.canonical_unit
                        metrics[key]["original_value"] = val
                        metrics[key]["original_unit"] = unit

                    if not result.in_range:
                        context.setdefault("warnings", []).append(
                            result.warning or f"{key} value {result.normalized_value} outside plausible range"
                        )

        # Normalize energy
        if "energy_usage_gwh" in metrics and isinstance(metrics["energy_usage_gwh"], dict):
            m = metrics["energy_usage_gwh"]
            unit = m.get("unit", "gwh").strip()
            val = m.get("value", 0)
            if val:
                result = self.normalize_energy(val, unit)
                if result.conversion_factor != 1.0:
                    normalization_log.append({
                        "field": "energy_usage_gwh",
                        "original": f"{val} {unit}",
                        "normalized": f"{result.normalized_value} GWh",
                        "factor": result.conversion_factor,
                    })
                    metrics["energy_usage_gwh"]["value"] = result.normalized_value
                    metrics["energy_usage_gwh"]["unit"] = "GWh"

        # Validate PUE
        if "pue" in metrics and isinstance(metrics["pue"], dict):
            pue_val = metrics["pue"].get("value", 0)
            lo, hi = PLAUSIBLE_RANGES["pue"]
            if not (lo <= pue_val <= hi):
                context.setdefault("warnings", []).append(
                    f"PUE value {pue_val} is outside plausible range ({lo}–{hi})"
                )
                normalization_log.append({
                    "field": "pue",
                    "issue": "out_of_range",
                    "value": pue_val,
                    "range": f"{lo}–{hi}",
                })

        # Validate renewable percentage
        if "renewable_pct" in metrics and isinstance(metrics["renewable_pct"], dict):
            renew_val = metrics["renewable_pct"].get("value", 0)
            lo, hi = PLAUSIBLE_RANGES["renewable_pct"]
            if not (lo <= renew_val <= hi):
                context.setdefault("warnings", []).append(
                    f"Renewable % value {renew_val} is outside plausible range ({lo}–{hi})"
                )

        context["normalization_log"] = normalization_log
        context["extracted_metrics"] = metrics

        if normalization_log:
            logger.info("normalization_applied",
                         conversions=len(normalization_log))

        return context

    def _normalize(
        self,
        value: float,
        unit: str,
        conversion_table: dict[str, float],
        canonical_unit: str,
        range_key: str | None = None,
    ) -> NormalizationResult:
        """Core normalization logic."""
        unit_lower = unit.lower().strip()

        # Find conversion factor
        factor = conversion_table.get(unit_lower)
        if factor is None:
            # Try partial match
            for key, f in conversion_table.items():
                if key in unit_lower or unit_lower in key:
                    factor = f
                    break

        if factor is None:
            # Unknown unit — assume already canonical with low confidence
            logger.warning("unknown_unit", unit=unit, assuming=canonical_unit)
            factor = 1.0

        normalized = value * factor

        # Range check
        in_range = True
        warning = None
        if range_key and range_key in PLAUSIBLE_RANGES:
            lo, hi = PLAUSIBLE_RANGES[range_key]
            if not (lo <= normalized <= hi):
                in_range = False
                warning = (
                    f"Normalized value {normalized:.6f} {canonical_unit} "
                    f"(from {value} {unit}) is outside plausible range "
                    f"({lo}–{hi} {canonical_unit})"
                )
                logger.warning("out_of_range", value=normalized,
                                unit=canonical_unit, range=f"{lo}-{hi}")

        return NormalizationResult(
            original_value=value,
            original_unit=unit,
            normalized_value=normalized,
            canonical_unit=canonical_unit,
            conversion_factor=factor,
            in_range=in_range,
            warning=warning,
        )

    @staticmethod
    def detect_unit(text: str) -> str | None:
        """Attempt to detect the unit from surrounding text."""
        text_lower = text.lower()
        unit_patterns = [
            ("MtCO2e", ["mtco2e", "million metric tons", "million tonnes"]),
            ("ktCO2e", ["ktco2e", "kilotonnes", "thousand tonnes"]),
            ("tCO2e", ["tco2e", "metric tons", "tonnes co2"]),
            ("GWh", ["gwh", "gw·h", "gigawatt"]),
            ("MWh", ["mwh", "megawatt"]),
            ("TWh", ["twh", "terawatt"]),
            ("gCO2/kWh", ["gco2/kwh", "grams co2 per kwh"]),
        ]
        for canonical, patterns in unit_patterns:
            for pat in patterns:
                if pat in text_lower:
                    return canonical
        return None
