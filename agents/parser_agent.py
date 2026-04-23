"""
Parser Agent — extracts structured ESG data from PDFs and HTML.

Responsibilities:
- Download and parse PDF reports
- Extract emissions metrics (Scope 1/2/3, PUE, renewable %)
- Normalize units and handle inconsistent formats
- Multi-source conflict resolution (prefer higher confidence)
- Output a unified schema
- Emit: STRUCTURED_DATA_READY (PARSED_DATA)
"""

from __future__ import annotations
from typing import Any
import structlog

from core.base_agent import BaseAgent
from core.memory import MemoryStore
from core.message_bus import MessageBus, MessageType
from core.normalization_layer import NormalizationLayer
from tools.pdf_parser import PDFParserTool
from tools.web_scraper import WebScraperTool
from models.company import CompanyEmissions

logger = structlog.get_logger(__name__)

# Unit normalization factors → convert to MtCO2e
UNIT_MULTIPLIERS = {
    "mtco2e": 1.0, "mt co2e": 1.0,
    "ktco2e": 0.001, "kt co2e": 0.001,
    "tco2e": 1e-6, "t co2e": 1e-6, "tonnes": 1e-6,
    "metric tons": 1e-6, "metric tonnes": 1e-6,
}


class ParserAgent(BaseAgent):
    """Extracts structured ESG metrics from documents."""

    name = "parser"
    description = "Extracts and normalizes ESG data from PDFs and web pages"

    def __init__(self, memory: MemoryStore, bus: MessageBus):
        super().__init__(memory, bus)
        self.pdf_parser = PDFParserTool()
        self.scraper = WebScraperTool()
        self.normalizer = NormalizationLayer()

    async def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        company = context["company"]
        year = context["year"]
        run_id = context["run_id"]
        pdf_links = context.get("pdf_links", [])
        profile = context.get("profile", {})
        source_trusts = context.get("source_trust_ranks", {})

        self.logger.info("parsing_started", company=company, pdfs=len(pdf_links))

        extracted_metrics: dict[str, Any] = {}
        all_assumptions: list[str] = []
        all_warnings: list[str] = []
        sources_used: list[str] = []
        source_conflicts: list[dict] = []

        # 1. Parse PDFs (top 3 by relevance/trust)
        sorted_pdfs = sorted(pdf_links, key=lambda p: p.get("trust", 0), reverse=True)
        for pdf_info in sorted_pdfs[:3]:
            url = pdf_info.get("url", "")
            try:
                parsed = await self.pdf_parser.parse_url(url)
                sources_used.append(url)
                trust = source_trusts.get(url, pdf_info.get("trust", 0.5))

                for metric in parsed.metrics:
                    existing = extracted_metrics.get(metric.name)
                    # Multi-source conflict resolution:
                    # Keep the value with higher (confidence × trust)
                    new_score = metric.confidence * trust
                    old_score = (existing.get("confidence", 0) *
                                 existing.get("trust", 0)) if existing else 0

                    if existing is not None and old_score > 0 and new_score > 0:
                        # Log conflict
                        if abs(metric.value - existing.get("value", 0)) > 0.001:
                            source_conflicts.append({
                                "metric": metric.name,
                                "source_a": existing.get("source", "unknown"),
                                "value_a": existing.get("value"),
                                "source_b": url,
                                "value_b": metric.value,
                                "winner": url if new_score > old_score else existing.get("source"),
                            })

                    if existing is None or new_score > old_score:
                        extracted_metrics[metric.name] = {
                            "value": metric.value, "unit": metric.unit,
                            "confidence": metric.confidence,
                            "trust": trust,
                            "source": url, "context": metric.context,
                        }

                self.log_decision(run_id, f"parsed_pdf_{len(sources_used)}",
                                  reasoning=f"Extracted {len(parsed.metrics)} metrics from {url}",
                                  inputs={"url": url, "metrics_found": [m.name for m in parsed.metrics]})

            except Exception as e:
                self.logger.warning("pdf_parse_failed", url=url, error=str(e))
                all_warnings.append(f"Failed to parse PDF: {url}")
                self.log_assumption(run_id,
                    f"Skipping unparseable PDF: {url}",
                    basis=f"Parse error: {e}",
                    impact="May have missed data from this source")

        # 2. Try scraping sustainability page tables
        web_sources = context.get("discovered_sources", [])
        for source in web_sources[:3]:
            if source.get("type") in ("search_result", "sustainability_report"):
                try:
                    tables = await self.scraper.extract_tables(source["url"])
                    self._extract_from_tables(tables, extracted_metrics, source["url"])
                    sources_used.append(source["url"])
                except Exception:
                    pass

        # 3. Fill from company profile (seed data) if missing
        if isinstance(profile, dict):
            if "pue" not in extracted_metrics and profile.get("reported_pue"):
                extracted_metrics["pue"] = {
                    "value": profile["reported_pue"], "unit": "",
                    "confidence": 0.6, "trust": 0.6,
                    "source": "company_profile",
                    "context": "From config/companies.json seed data",
                }
                all_assumptions.append(f"PUE ({profile['reported_pue']}) taken from seed data")
                self.log_assumption(run_id,
                    f"PUE value {profile['reported_pue']} from seed data",
                    basis="Not found in parsed reports",
                    impact="±15% impact on Scope 2 estimate if PUE is inaccurate")

            if "renewable_pct" not in extracted_metrics and profile.get("reported_renewable_pct"):
                extracted_metrics["renewable_pct"] = {
                    "value": profile["reported_renewable_pct"], "unit": "%",
                    "confidence": 0.6, "trust": 0.6,
                    "source": "company_profile",
                    "context": "From config/companies.json seed data",
                }
                all_assumptions.append(
                    f"Renewable % ({profile['reported_renewable_pct']}%) taken from seed data"
                )

        # 4. Log source conflicts
        if source_conflicts:
            self.log_decision(run_id, "source_conflicts_resolved",
                              reasoning=f"Resolved {len(source_conflicts)} metric conflicts using trust×confidence",
                              inputs={"conflicts": source_conflicts})
            context["source_conflicts"] = source_conflicts

        # 5. Apply normalization layer
        context["extracted_metrics"] = extracted_metrics
        context = self.normalizer.normalize_context(context)
        extracted_metrics = context.get("extracted_metrics", extracted_metrics)

        # 6. Build CompanyEmissions from extracted metrics
        emissions = CompanyEmissions(
            company_name=company,
            reporting_year=year,
            scope_1_emissions=self._get_normalized(extracted_metrics, "scope_1"),
            scope_2_emissions=self._get_normalized(extracted_metrics, "scope_2"),
            scope_3_emissions=self._get_normalized(extracted_metrics, "scope_3"),
            total_emissions=self._get_normalized(extracted_metrics, "total_emissions"),
            source_type="reported" if sources_used else "assumed",
            confidence=self._calc_confidence(extracted_metrics),
        )

        # 7. Log missing data warnings
        for scope in ["scope_1", "scope_2", "scope_3"]:
            if scope not in extracted_metrics:
                all_warnings.append(f"Missing {scope} emissions data")
                self.log_assumption(run_id,
                    f"{scope} emissions data not found in any source",
                    basis=f"Searched {len(sources_used)} sources",
                    impact=f"Cannot validate reported vs estimated for {scope}")

        # 8. Store results
        self.memory.store_extracted(run_id, self.name, "emissions",
                                    emissions.model_dump(), confidence=emissions.confidence)
        self.memory.store_extracted(run_id, self.name, "raw_metrics",
                                    extracted_metrics, confidence=0.7)

        for assumption in all_assumptions:
            self.log_assumption(run_id, assumption)

        # 9. Update context
        context["emissions"] = emissions.model_dump()
        context["extracted_metrics"] = extracted_metrics
        context["parser_sources"] = sources_used
        context["parser_confidence"] = emissions.confidence
        context["warnings"] = context.get("warnings", []) + all_warnings
        context["assumptions"] = context.get("assumptions", []) + all_assumptions

        await self.emit(MessageType.PARSED_DATA, {
            "metrics_count": len(extracted_metrics),
            "confidence": emissions.confidence,
            "sources_used": len(sources_used),
            "conflicts_resolved": len(source_conflicts),
        }, correlation_id=run_id)

        self.logger.info("parsing_complete", metrics=len(extracted_metrics),
                         confidence=emissions.confidence,
                         conflicts=len(source_conflicts))
        return context

    def _extract_from_tables(self, tables: list, metrics: dict, source: str) -> None:
        """Try to extract metrics from HTML tables."""
        keywords = {
            "scope 1": "scope_1", "scope 2": "scope_2", "scope 3": "scope_3",
            "pue": "pue", "renewable": "renewable_pct",
            "total emissions": "total_emissions", "energy consumption": "energy_usage_gwh",
        }
        for table in tables:
            for row in table:
                row_text = " ".join(str(c).lower() for c in row)
                for keyword, metric_name in keywords.items():
                    if keyword in row_text:
                        for cell in row:
                            try:
                                val = float(str(cell).replace(",", "").strip())
                                if val > 0 and metric_name not in metrics:
                                    metrics[metric_name] = {
                                        "value": val, "unit": "unknown",
                                        "confidence": 0.5, "trust": 0.5,
                                        "source": source,
                                        "context": row_text[:100],
                                    }
                                    break
                            except (ValueError, TypeError):
                                continue

    def _get_normalized(self, metrics: dict, key: str) -> float | None:
        """Get a metric value normalized to MtCO2e."""
        if key not in metrics:
            return None
        m = metrics[key]
        val = m["value"]
        unit = m.get("unit", "").lower().strip()
        multiplier = UNIT_MULTIPLIERS.get(unit, 1e-6)  # Default: assume tonnes
        return val * multiplier

    def _calc_confidence(self, metrics: dict) -> float:
        """Calculate overall parsing confidence."""
        if not metrics:
            return 10.0
        total = sum(m.get("confidence", 0.5) for m in metrics.values())
        avg = (total / len(metrics)) * 100
        completeness_bonus = min(20, len(metrics) * 3)
        return min(95, avg + completeness_bonus)
