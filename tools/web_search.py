"""
Web Search Tool — wraps Tavily or falls back to a lightweight scraper.

Used by the Scout Agent to discover sustainability reports, ESG filings,
news articles, and regulatory disclosures.
"""

from __future__ import annotations

import httpx
import structlog
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from config.settings import settings
from core.exceptions import ToolExecutionError, RateLimitError

logger = structlog.get_logger(__name__)


class SearchResult:
    """A single search result."""
    def __init__(self, title: str, url: str, snippet: str, score: float = 0.0):
        self.title = title
        self.url = url
        self.snippet = snippet
        self.score = score

    def to_dict(self) -> dict:
        return {"title": self.title, "url": self.url, "snippet": self.snippet, "score": self.score}


class WebSearchTool:
    """
    Search the web for ESG-related documents.

    Priority: Tavily API → DuckDuckGo HTML fallback
    """

    def __init__(self):
        self.api_key = settings.TAVILY_API_KEY
        self.timeout = settings.HTTP_TIMEOUT

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=30),
        retry=retry_if_exception_type(httpx.TimeoutException),
    )
    async def search(self, query: str, max_results: int = 10,
                     search_depth: str = "advanced") -> list[SearchResult]:
        """
        Execute a web search.

        Args:
            query: Search query string
            max_results: Maximum results to return
            search_depth: 'basic' or 'advanced'

        Returns:
            List of SearchResult objects
        """
        if self.api_key:
            return await self._tavily_search(query, max_results, search_depth)
        return await self._fallback_search(query, max_results)

    async def _tavily_search(self, query: str, max_results: int,
                              search_depth: str) -> list[SearchResult]:
        """Search using Tavily API."""
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            try:
                resp = await client.post(
                    "https://api.tavily.com/search",
                    json={
                        "api_key": self.api_key,
                        "query": query,
                        "search_depth": search_depth,
                        "max_results": max_results,
                        "include_answer": False,
                    },
                )
                if resp.status_code == 429:
                    raise RateLimitError("Tavily rate limit hit", tool_name="web_search")
                resp.raise_for_status()
                data = resp.json()

                results = []
                for item in data.get("results", []):
                    results.append(SearchResult(
                        title=item.get("title", ""),
                        url=item.get("url", ""),
                        snippet=item.get("content", ""),
                        score=item.get("score", 0.0),
                    ))
                logger.info("tavily_search_complete", query=query, results=len(results))
                return results

            except httpx.HTTPStatusError as e:
                raise ToolExecutionError(f"Tavily API error: {e}", tool_name="web_search")

    async def _fallback_search(self, query: str, max_results: int) -> list[SearchResult]:
        """Fallback: DuckDuckGo HTML scraping (no API key needed)."""
        async with httpx.AsyncClient(
            timeout=self.timeout,
            headers={"User-Agent": settings.USER_AGENT},
            follow_redirects=True,
        ) as client:
            try:
                resp = await client.get(
                    "https://html.duckduckgo.com/html/",
                    params={"q": query},
                )
                resp.raise_for_status()

                from bs4 import BeautifulSoup
                soup = BeautifulSoup(resp.text, "lxml")
                results = []

                for result_div in soup.select(".result")[:max_results]:
                    title_el = result_div.select_one(".result__title a")
                    snippet_el = result_div.select_one(".result__snippet")
                    if title_el:
                        url = title_el.get("href", "")
                        # DuckDuckGo wraps URLs in redirects
                        if "uddg=" in url:
                            from urllib.parse import unquote, parse_qs, urlparse
                            parsed = urlparse(url)
                            url = unquote(parse_qs(parsed.query).get("uddg", [url])[0])

                        results.append(SearchResult(
                            title=title_el.get_text(strip=True),
                            url=url,
                            snippet=snippet_el.get_text(strip=True) if snippet_el else "",
                            score=0.5,
                        ))

                logger.info("fallback_search_complete", query=query, results=len(results))
                return results

            except Exception as e:
                raise ToolExecutionError(f"Fallback search failed: {e}", tool_name="web_search")

    async def search_esg_reports(self, company: str, year: int) -> list[SearchResult]:
        """Specialized search for ESG/sustainability reports."""
        queries = [
            f"{company} sustainability report {year} PDF",
            f"{company} ESG report {year} carbon emissions",
            f"{company} environmental report {year} scope 1 2 3",
            f'"{company}" annual report {year} data center energy',
        ]
        all_results: list[SearchResult] = []
        seen_urls: set[str] = set()

        for q in queries:
            results = await self.search(q, max_results=5, search_depth="basic")
            for r in results:
                if r.url not in seen_urls:
                    seen_urls.add(r.url)
                    all_results.append(r)

        # Sort by relevance score descending
        all_results.sort(key=lambda r: r.score, reverse=True)
        return all_results
