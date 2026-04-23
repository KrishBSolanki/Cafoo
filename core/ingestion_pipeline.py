"""
Ingestion Pipeline — pulls data from Scout, stores raw + parsed results.

Responsible for:
- Receiving raw discovery data from Scout Agent
- Downloading and caching raw files (PDFs, HTML)
- Routing raw data to Parser Agent via message bus
- Storing both raw and parsed artefacts in memory + filesystem
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import structlog

from config.settings import settings
from core.memory import MemoryStore
from core.message_bus import MessageBus, Message, MessageType

logger = structlog.get_logger(__name__)


class IngestionPipeline:
    """
    Data ingestion layer between Scout discovery and Parser extraction.

    Flow:
      Scout emits DISCOVERY_RESULT →
        IngestionPipeline.ingest() →
          downloads raw files →
          stores in data/raw/ →
          enriches context for Parser
    """

    def __init__(self, memory: MemoryStore, bus: MessageBus):
        self.memory = memory
        self.bus = bus
        self.raw_dir = settings.raw_data_dir
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    async def ingest(self, context: dict[str, Any]) -> dict[str, Any]:
        """
        Ingest discovered sources: download, cache, and prepare for parsing.

        Args:
            context: Pipeline context with 'discovered_sources' and 'pdf_links'.

        Returns:
            Updated context with 'ingested_files' and 'ingestion_metadata'.
        """
        run_id = context["run_id"]
        company = context["company"]
        year = context["year"]

        sources = context.get("discovered_sources", [])
        pdf_links = context.get("pdf_links", [])

        logger.info("ingestion_started", company=company,
                     sources=len(sources), pdfs=len(pdf_links))

        ingested_files: list[dict] = []
        ingestion_warnings: list[str] = []

        # 1. Download and cache PDF files
        for pdf_info in pdf_links[:5]:  # Limit to 5 PDFs
            url = pdf_info.get("url", "")
            if not url:
                continue
            try:
                file_meta = await self._download_and_cache(
                    url, company, year, file_type="pdf"
                )
                ingested_files.append(file_meta)
            except Exception as e:
                logger.warning("pdf_download_failed", url=url, error=str(e))
                ingestion_warnings.append(f"Failed to download PDF: {url}")

        # 2. Cache web page snapshots for relevant sources
        for source in sources[:5]:
            url = source.get("url", "")
            if not url or url.lower().endswith(".pdf"):
                continue
            try:
                file_meta = await self._download_and_cache(
                    url, company, year, file_type="html"
                )
                ingested_files.append(file_meta)
            except Exception as e:
                logger.debug("html_cache_failed", url=url, error=str(e))

        # 3. Store ingestion metadata in memory
        ingestion_meta = {
            "run_id": run_id,
            "company": company,
            "year": year,
            "total_sources": len(sources),
            "total_pdfs": len(pdf_links),
            "files_ingested": len(ingested_files),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        self.memory.store_extracted(
            run_id, "ingestion_pipeline", "ingestion_metadata",
            ingestion_meta, confidence=0.8
        )

        # 4. Store raw source index
        source_index = {
            "sources": [
                {
                    "url": s.get("url"),
                    "title": s.get("title"),
                    "type": s.get("type"),
                    "score": s.get("score", 0),
                }
                for s in sources
            ],
            "pdf_links": [
                {"url": p.get("url"), "title": p.get("title")}
                for p in pdf_links
            ],
        }
        self._save_json(
            source_index, company, year, "source_index.json"
        )

        # 5. Update context
        context["ingested_files"] = ingested_files
        context["ingestion_metadata"] = ingestion_meta
        context["warnings"] = context.get("warnings", []) + ingestion_warnings

        logger.info("ingestion_complete", files=len(ingested_files))
        return context

    async def _download_and_cache(
        self, url: str, company: str, year: int, file_type: str
    ) -> dict:
        """Download a file and cache it locally."""
        url_hash = hashlib.md5(url.encode()).hexdigest()[:12]
        safe_company = company.lower().replace(" ", "_")
        ext = "pdf" if file_type == "pdf" else "html"
        filename = f"{safe_company}_{year}_{url_hash}.{ext}"
        filepath = self.raw_dir / filename

        if filepath.exists():
            logger.debug("cache_hit", file=filename)
            return {
                "url": url,
                "local_path": str(filepath),
                "type": file_type,
                "cached": True,
                "size_bytes": filepath.stat().st_size,
            }

        async with httpx.AsyncClient(
            timeout=60,
            follow_redirects=True,
            headers={"User-Agent": settings.USER_AGENT},
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()

            filepath.write_bytes(resp.content)
            logger.info("file_downloaded", url=url, file=filename,
                         size=len(resp.content))

            return {
                "url": url,
                "local_path": str(filepath),
                "type": file_type,
                "cached": False,
                "size_bytes": len(resp.content),
                "content_type": resp.headers.get("content-type", ""),
            }

    def _save_json(
        self, data: dict, company: str, year: int, filename: str
    ) -> Path:
        """Save a JSON file to the processed data directory."""
        processed_dir = settings.processed_data_dir
        processed_dir.mkdir(parents=True, exist_ok=True)
        safe_company = company.lower().replace(" ", "_")
        filepath = processed_dir / f"{safe_company}_{year}_{filename}"
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)
        return filepath
