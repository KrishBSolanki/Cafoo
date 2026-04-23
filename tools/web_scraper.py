"""
Web Scraper Tool — extracts text and tables from HTML pages.

Used by Scout and Parser agents to scrape sustainability pages,
press releases, and data center listings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import httpx
import structlog
from bs4 import BeautifulSoup
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import settings
from core.exceptions import ToolExecutionError

logger = structlog.get_logger(__name__)


@dataclass
class ScrapedPage:
    """Structured output from a scraped page."""
    url: str
    title: str = ""
    text: str = ""
    tables: list[list[list[str]]] = field(default_factory=list)  # list of tables, each is list of rows
    links: list[dict[str, str]] = field(default_factory=list)    # [{"text": ..., "href": ...}]
    meta: dict[str, str] = field(default_factory=dict)
    status_code: int = 0

    def to_dict(self) -> dict:
        return {
            "url": self.url, "title": self.title,
            "text_length": len(self.text),
            "tables_count": len(self.tables),
            "links_count": len(self.links),
        }


class WebScraperTool:
    """Scrape web pages and extract structured content."""

    def __init__(self):
        self.timeout = settings.HTTP_TIMEOUT
        self.headers = {
            "User-Agent": settings.USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        }

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=15))
    async def scrape(self, url: str) -> ScrapedPage:
        """Scrape a URL and return structured content."""
        async with httpx.AsyncClient(
            timeout=self.timeout, headers=self.headers, follow_redirects=True
        ) as client:
            try:
                resp = await client.get(url)
                resp.raise_for_status()

                soup = BeautifulSoup(resp.text, "lxml")
                page = ScrapedPage(url=url, status_code=resp.status_code)

                # Title
                title_tag = soup.find("title")
                page.title = title_tag.get_text(strip=True) if title_tag else ""

                # Meta tags
                for meta in soup.find_all("meta"):
                    name = meta.get("name", meta.get("property", ""))
                    content = meta.get("content", "")
                    if name and content:
                        page.meta[name] = content

                # Remove noise
                for tag in soup.find_all(["script", "style", "nav", "footer", "header"]):
                    tag.decompose()

                # Main text
                page.text = self._clean_text(soup.get_text())

                # Tables
                for table in soup.find_all("table"):
                    rows = []
                    for tr in table.find_all("tr"):
                        cells = [td.get_text(strip=True) for td in tr.find_all(["td", "th"])]
                        if cells:
                            rows.append(cells)
                    if rows:
                        page.tables.append(rows)

                # Links (especially PDF links)
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if any(kw in href.lower() for kw in [".pdf", "sustainability", "esg", "carbon", "environment"]):
                        page.links.append({"text": a.get_text(strip=True), "href": href})

                logger.info("page_scraped", url=url, text_len=len(page.text), tables=len(page.tables))
                return page

            except httpx.HTTPStatusError as e:
                raise ToolExecutionError(f"HTTP {e.response.status_code} for {url}", tool_name="web_scraper")
            except Exception as e:
                raise ToolExecutionError(f"Scrape failed: {e}", tool_name="web_scraper")

    def _clean_text(self, text: str) -> str:
        """Normalize whitespace in scraped text."""
        text = re.sub(r"\s+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    async def find_pdf_links(self, url: str) -> list[dict[str, str]]:
        """Find all PDF links on a page."""
        page = await self.scrape(url)
        return [link for link in page.links if ".pdf" in link.get("href", "").lower()]

    async def extract_tables(self, url: str) -> list[list[list[str]]]:
        """Extract only tables from a page."""
        page = await self.scrape(url)
        return page.tables
