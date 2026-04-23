"""
PDF Parser Tool — extracts text, tables, and metrics from PDF reports.

Handles sustainability reports, 10-K filings, and ESG disclosures.
Uses pdfplumber for text+tables, with regex-based metric extraction.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import httpx
import structlog

from config.settings import settings
from core.exceptions import ParseError, ToolExecutionError

logger = structlog.get_logger(__name__)


@dataclass
class ExtractedMetric:
    """A single extracted metric from a PDF."""
    name: str
    value: float
    unit: str
    page: int
    context: str  # Surrounding text for verification
    confidence: float = 0.0


@dataclass
class ParsedPDF:
    """Structured output from a parsed PDF."""
    source: str  # URL or file path
    total_pages: int = 0
    text: str = ""
    tables: list[list[list[str]]] = field(default_factory=list)
    metrics: list[ExtractedMetric] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# Regex patterns for ESG metrics
METRIC_PATTERNS = {
    "scope_1": [
        r"scope\s*1[^:]*?:?\s*([\d,.]+)\s*(mt?\s*co2e?|tonnes?|metric\s*tons?)",
        r"direct\s+emissions[^:]*?:?\s*([\d,.]+)\s*(mt?\s*co2e?|tonnes?)",
    ],
    "scope_2": [
        r"scope\s*2[^:]*?:?\s*([\d,.]+)\s*(mt?\s*co2e?|tonnes?|metric\s*tons?)",
        r"indirect\s+emissions[^:]*?:?\s*([\d,.]+)\s*(mt?\s*co2e?|tonnes?)",
    ],
    "scope_3": [
        r"scope\s*3[^:]*?:?\s*([\d,.]+)\s*(mt?\s*co2e?|tonnes?|metric\s*tons?)",
        r"value\s+chain\s+emissions[^:]*?:?\s*([\d,.]+)",
    ],
    "pue": [
        r"pue[^:]*?:?\s*([\d.]+)",
        r"power\s+usage\s+effectiveness[^:]*?:?\s*([\d.]+)",
    ],
    "renewable_pct": [
        r"([\d.]+)\s*%\s*renewable",
        r"renewable\s+energy[^:]*?:?\s*([\d.]+)\s*%",
    ],
    "energy_usage_gwh": [
        r"energy\s+(?:consumption|usage|use)[^:]*?:?\s*([\d,.]+)\s*(?:gwh|gw·?h)",
        r"([\d,.]+)\s*(?:gwh|gw·?h)\s*(?:of\s+)?(?:electricity|energy)",
    ],
    "total_emissions": [
        r"total\s+(?:ghg\s+)?emissions[^:]*?:?\s*([\d,.]+)\s*(mt?\s*co2e?|tonnes?)",
        r"total\s+carbon[^:]*?:?\s*([\d,.]+)\s*(mt?\s*co2e?|tonnes?)",
    ],
}


class PDFParserTool:
    """Parse PDF documents and extract structured ESG data."""

    def __init__(self):
        self.timeout = settings.HTTP_TIMEOUT

    async def parse_url(self, url: str) -> ParsedPDF:
        """Download and parse a PDF from a URL."""
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
                resp = await client.get(url, headers={"User-Agent": settings.USER_AGENT})
                resp.raise_for_status()
                if "pdf" not in resp.headers.get("content-type", "").lower():
                    raise ParseError(f"URL does not point to a PDF: {url}", agent="pdf_parser")
                return await self._parse_bytes(resp.content, source=url)
        except httpx.HTTPError as e:
            raise ToolExecutionError(f"Failed to download PDF: {e}", tool_name="pdf_parser")

    async def parse_file(self, path: str | Path) -> ParsedPDF:
        """Parse a local PDF file."""
        p = Path(path)
        if not p.exists():
            raise ParseError(f"File not found: {path}", agent="pdf_parser")
        return await self._parse_bytes(p.read_bytes(), source=str(p))

    async def _parse_bytes(self, pdf_bytes: bytes, source: str) -> ParsedPDF:
        """Core parsing logic using pdfplumber."""
        result = ParsedPDF(source=source)

        try:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
                result.total_pages = len(pdf.pages)
                all_text_parts = []

                for i, page in enumerate(pdf.pages):
                    try:
                        text = page.extract_text() or ""
                        all_text_parts.append(text)

                        # Extract tables from page
                        for table in page.extract_tables() or []:
                            cleaned = []
                            for row in table:
                                cleaned.append([str(cell).strip() if cell else "" for cell in row])
                            if cleaned:
                                result.tables.append(cleaned)
                    except Exception as e:
                        result.errors.append(f"Page {i+1}: {e}")

                result.text = "\n".join(all_text_parts)

                # Extract metrics using regex
                result.metrics = self._extract_metrics(result.text)

        except ImportError:
            result.errors.append("pdfplumber not installed")
        except Exception as e:
            result.errors.append(f"PDF parse error: {e}")

        logger.info("pdf_parsed", source=source, pages=result.total_pages,
                     tables=len(result.tables), metrics=len(result.metrics))
        return result

    def _extract_metrics(self, text: str) -> list[ExtractedMetric]:
        """Extract ESG metrics from text using regex patterns."""
        metrics = []
        text_lower = text.lower()

        for metric_name, patterns in METRIC_PATTERNS.items():
            for pattern in patterns:
                for match in re.finditer(pattern, text_lower):
                    try:
                        value_str = match.group(1).replace(",", "")
                        value = float(value_str)

                        # Get context (50 chars around match)
                        start = max(0, match.start() - 50)
                        end = min(len(text_lower), match.end() + 50)
                        context = text_lower[start:end].strip()

                        unit = match.group(2) if match.lastindex >= 2 else ""

                        # Basic confidence: higher if the value is in a plausible range
                        confidence = self._assess_confidence(metric_name, value)

                        metrics.append(ExtractedMetric(
                            name=metric_name, value=value, unit=unit,
                            page=0, context=context, confidence=confidence,
                        ))
                    except (ValueError, IndexError):
                        continue

        # Deduplicate: keep highest confidence per metric
        best: dict[str, ExtractedMetric] = {}
        for m in metrics:
            if m.name not in best or m.confidence > best[m.name].confidence:
                best[m.name] = m

        return list(best.values())

    def _assess_confidence(self, metric_name: str, value: float) -> float:
        """Heuristic confidence based on plausible ranges."""
        ranges = {
            "pue": (1.0, 2.5),
            "renewable_pct": (0, 100),
            "scope_1": (0, 100),        # MtCO2e for big tech
            "scope_2": (0, 100),
            "scope_3": (0, 500),
            "energy_usage_gwh": (0, 200000),
            "total_emissions": (0, 500),
        }
        if metric_name in ranges:
            lo, hi = ranges[metric_name]
            if lo <= value <= hi:
                return 0.7
            return 0.3
        return 0.5
