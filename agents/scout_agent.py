"""
Scout Agent — discovers ESG reports, filings, and sustainability data.

Responsibilities:
- Search for sustainability reports, 10-K filings, blog posts
- Discover data center listings and infrastructure pages
- Detect updates over time (stateful monitoring)
- Rank and deduplicate discovered sources
- Multi-source conflict resolution with trust ranking
- Emit: RAW_DATA_FOUND (DISCOVERY_RESULT)
"""

from __future__ import annotations
from typing import Any
from datetime import datetime, timezone
import structlog

from core.base_agent import BaseAgent
from core.memory import MemoryStore
from core.message_bus import MessageBus, MessageType
from core.exceptions import DataSourceUnavailable
from tools.web_search import WebSearchTool
from tools.web_scraper import WebScraperTool

logger = structlog.get_logger(__name__)

# Source trust ranking (higher = more trusted)
SOURCE_TRUST_RANKS = {
    "sustainability_report": 0.95,
    "10k_filing": 0.92,
    "sec_filing": 0.90,
    "cdp_disclosure": 0.88,
    "press_release": 0.60,
    "news_article": 0.50,
    "blog_post": 0.40,
    "unknown": 0.30,
}


class ScoutAgent(BaseAgent):
    """Discovers and ranks ESG data sources for a target company."""

    name = "scout"
    description = "Discovers ESG reports, filings, and sustainability disclosures"

    def __init__(self, memory: MemoryStore, bus: MessageBus):
        super().__init__(memory, bus)
        self.search_tool = WebSearchTool()
        self.scraper = WebScraperTool()

    async def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        company = context["company"]
        year = context["year"]
        run_id = context["run_id"]
        profile = context.get("profile", {})

        self.logger.info("scouting_started", company=company, year=year)

        discovered_sources: list[dict] = []
        pdf_links: list[dict] = []

        # 1. Search for sustainability/ESG reports
        try:
            search_results = await self.search_tool.search_esg_reports(company, year)
            for r in search_results:
                source_type = self._classify_source(r.url, r.title, r.snippet)
                trust = SOURCE_TRUST_RANKS.get(source_type, 0.30)
                source = {
                    "title": r.title, "url": r.url, "snippet": r.snippet,
                    "score": r.score, "type": source_type,
                    "trust_rank": trust,
                    "discovered_at": datetime.now(timezone.utc).isoformat(),
                }
                discovered_sources.append(source)
                if r.url.lower().endswith(".pdf"):
                    pdf_links.append({"url": r.url, "title": r.title, "trust": trust})

            self.log_decision(run_id, "esg_search_complete",
                              reasoning=f"ESG search returned {len(search_results)} results",
                              inputs={"company": company, "year": year})
        except Exception as e:
            self.logger.warning("search_failed", error=str(e))
            self.log_decision(run_id, "search_partial_failure",
                              reasoning=f"Web search failed: {e}")
            self.log_assumption(run_id,
                "Proceeding without web search results",
                basis=f"Search API error: {e}",
                impact="Reduced source coverage — may lower confidence")

        # 2. Scrape known sustainability page for PDF links
        sus_url = profile.get("sustainability_url") if isinstance(profile, dict) else None
        if sus_url:
            try:
                page_pdfs = await self.scraper.find_pdf_links(sus_url)
                for link in page_pdfs:
                    href = link.get("href", "")
                    if not href.startswith("http"):
                        from urllib.parse import urljoin
                        href = urljoin(sus_url, href)
                    pdf_links.append({
                        "url": href, "title": link.get("text", ""),
                        "trust": SOURCE_TRUST_RANKS["sustainability_report"],
                    })
                self.log_decision(run_id, "sustainability_page_scraped",
                                  reasoning=f"Found {len(page_pdfs)} PDFs from {sus_url}")
            except Exception as e:
                self.logger.warning("sustainability_page_scrape_failed", error=str(e))
                self.log_assumption(run_id,
                    "Sustainability page unavailable — relying on search results only",
                    basis=f"Scrape error: {e}",
                    impact="May miss primary sustainability report PDF")

        # 3. Search for 10-K / annual report
        try:
            legal_name = profile.get("legal_name", company) if isinstance(profile, dict) else company
            sec_results = await self.search_tool.search(
                f"{legal_name} 10-K annual report {year} SEC filing energy",
                max_results=5
            )
            for r in sec_results:
                discovered_sources.append({
                    "title": r.title, "url": r.url, "snippet": r.snippet,
                    "score": r.score, "type": "sec_filing",
                    "trust_rank": SOURCE_TRUST_RANKS["sec_filing"],
                    "discovered_at": datetime.now(timezone.utc).isoformat(),
                })
        except Exception as e:
            self.logger.warning("sec_search_failed", error=str(e))

        # 4. Deduplicate by URL
        seen_urls: set[str] = set()
        unique_sources = []
        for s in discovered_sources:
            if s["url"] not in seen_urls:
                seen_urls.add(s["url"])
                unique_sources.append(s)

        unique_pdfs = []
        seen_pdf_urls: set[str] = set()
        for p in pdf_links:
            if p["url"] not in seen_pdf_urls:
                seen_pdf_urls.add(p["url"])
                unique_pdfs.append(p)

        # 5. Rank sources by trust (multi-source conflict resolution)
        unique_sources.sort(key=lambda s: s.get("trust_rank", 0), reverse=True)
        unique_pdfs.sort(key=lambda p: p.get("trust", 0), reverse=True)

        # 6. Check temporal updates — compare with previous runs
        temporal_change = self._check_temporal_updates(company, unique_sources)

        # 7. Store in memory
        self.memory.store_extracted(
            run_id, self.name, "discovered_sources",
            {"sources": unique_sources, "pdf_links": unique_pdfs,
             "temporal_change": temporal_change},
            confidence=0.7 if unique_sources else 0.2,
        )

        self.log_decision(run_id, "discovery_complete",
                          reasoning=f"Found {len(unique_sources)} sources and {len(unique_pdfs)} PDFs, "
                                    f"sorted by trust rank",
                          inputs={"company": company, "year": year,
                                  "top_source_trust": unique_sources[0].get("trust_rank") if unique_sources else 0})

        # 8. Update context
        context["discovered_sources"] = unique_sources
        context["pdf_links"] = unique_pdfs
        context["scout_confidence"] = min(90, len(unique_sources) * 10 + len(unique_pdfs) * 15)
        context["source_trust_ranks"] = {
            s["url"]: s.get("trust_rank", 0.3) for s in unique_sources
        }
        if temporal_change:
            context["temporal_change"] = temporal_change

        # Emit result
        await self.emit(MessageType.DISCOVERY_RESULT, {
            "sources_count": len(unique_sources),
            "pdf_count": len(unique_pdfs),
            "confidence": context["scout_confidence"],
            "top_trust_rank": unique_sources[0].get("trust_rank", 0) if unique_sources else 0,
        }, correlation_id=run_id)

        self.logger.info("scouting_complete", sources=len(unique_sources), pdfs=len(unique_pdfs))
        return context

    async def handle_error(self, error: Exception, context: dict[str, Any]) -> dict[str, Any] | None:
        """On failure, return context with empty sources so pipeline can continue with seed data."""
        run_id = context.get("run_id", "unknown")
        self.logger.warning("scout_recovery", error=str(error))
        self.log_assumption(run_id,
            "Scout agent failed — using seed data only",
            basis=f"Error: {error}",
            impact="No live data discovered; relying entirely on seed/profile data")
        context["discovered_sources"] = []
        context["pdf_links"] = []
        context["scout_confidence"] = 10
        context["source_trust_ranks"] = {}
        context["warnings"] = context.get("warnings", []) + [
            "Scout agent failed — using seed data only"
        ]
        return context

    def _classify_source(self, url: str, title: str, snippet: str) -> str:
        """Classify a source by its URL and content indicators."""
        combined = f"{url} {title} {snippet}".lower()
        if "sustainability" in combined and ".pdf" in url.lower():
            return "sustainability_report"
        if "10-k" in combined or "sec.gov" in combined or "annual report" in combined:
            return "sec_filing"
        if "cdp" in combined:
            return "cdp_disclosure"
        if "press" in combined or "newsroom" in combined:
            return "press_release"
        if ".pdf" in url.lower():
            return "sustainability_report"
        if "blog" in combined:
            return "blog_post"
        return "search_result"

    def _check_temporal_updates(self, company: str, current_sources: list[dict]) -> dict | None:
        """Compare current discovery with previous runs to detect changes."""
        try:
            previous = self.memory.get_temporal(company, "source_count", years=3)
            if previous:
                prev_count = previous[0].get("metric_value", 0)
                curr_count = len(current_sources)
                delta = curr_count - prev_count
                return {
                    "previous_source_count": prev_count,
                    "current_source_count": curr_count,
                    "delta": delta,
                    "trend": "increased" if delta > 0 else "decreased" if delta < 0 else "stable",
                }
            # Store current for future comparison
            self.memory.store_temporal(
                company, datetime.now(timezone.utc).year,
                "source_count", len(current_sources),
                source="scout_agent"
            )
        except Exception:
            pass
        return None
