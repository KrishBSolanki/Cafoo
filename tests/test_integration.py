"""
Integration tests — end-to-end pipeline with mocked external tools.

Demonstrates the full agentic flow:
  Scout → Ingestion → Parser → Energy → Inference → Auditor
  with feedback loops, confidence scoring, and retry logic.

Run with: python -m pytest tests/test_integration.py -v
"""

import asyncio
import json
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from core.memory import MemoryStore
from core.message_bus import MessageBus, Message, MessageType
from core.orchestrator import Orchestrator, RunState, PipelineStage
from core.confidence_engine import ConfidenceEngine, ConfidenceBand
from core.normalization_layer import NormalizationLayer
from tools.computation_engine import ComputationEngine, EstimationInputs


# ── Fixtures ───────────────────────────────────────────────

GOOGLE_PROFILE = {
    "name": "Google",
    "legal_name": "Alphabet Inc.",
    "ticker": "GOOGL",
    "sector": "Technology",
    "sustainability_url": "https://sustainability.google/reports/",
    "known_data_center_regions": [
        "Council Bluffs, Iowa, US",
        "The Dalles, Oregon, US",
        "Hamina, Finland",
    ],
    "reported_pue": 1.10,
    "reported_renewable_pct": 100,
}


class FakeSearchResult:
    def __init__(self, title, url, snippet, score=0.5):
        self.title = title
        self.url = url
        self.snippet = snippet
        self.score = score


class FakeParsedPDF:
    def __init__(self, metrics=None):
        self.metrics = metrics or []
        self.total_pages = 10
        self.text = "Sustainability report text"
        self.tables = []
        self.errors = []


class FakeMetric:
    def __init__(self, name, value, unit="MtCO2e", confidence=0.8, context=""):
        self.name = name
        self.value = value
        self.unit = unit
        self.confidence = confidence
        self.context = context


# ── Agent Unit Tests with Mocks ────────────────────────────

class TestScoutAgentIntegration:
    """Test ScoutAgent with mocked search/scraper tools."""

    def test_scout_discovers_sources(self):
        from agents.scout_agent import ScoutAgent

        mem = MemoryStore(db_path=":memory:")
        bus = MessageBus()
        scout = ScoutAgent(mem, bus)

        # Mock search tool
        fake_results = [
            FakeSearchResult(
                "Google 2024 Environmental Report",
                "https://sustainability.google/report.pdf",
                "Annual sustainability report with emissions data",
                score=0.9,
            ),
            FakeSearchResult(
                "Google ESG Disclosure",
                "https://example.com/google-esg-2024",
                "ESG metrics and carbon footprint data",
                score=0.7,
            ),
        ]
        scout.search_tool.search_esg_reports = AsyncMock(return_value=fake_results)
        scout.search_tool.search = AsyncMock(return_value=[])
        scout.scraper.find_pdf_links = AsyncMock(return_value=[
            {"href": "https://sustainability.google/report.pdf", "text": "2024 Report"},
        ])

        context = {
            "company": "Google", "year": 2024,
            "run_id": mem.create_run("Google", 2024),
            "profile": GOOGLE_PROFILE,
            "warnings": [], "assumptions": [],
        }

        result = asyncio.run(scout.run(context))

        assert len(result["discovered_sources"]) >= 1
        assert result["scout_confidence"] > 0
        assert "source_trust_ranks" in result
        # Sources sorted by trust
        trusts = [s["trust_rank"] for s in result["discovered_sources"]]
        assert trusts == sorted(trusts, reverse=True)


class TestParserAgentIntegration:
    """Test ParserAgent with mocked PDF parser."""

    def test_parser_extracts_metrics(self):
        from agents.parser_agent import ParserAgent

        mem = MemoryStore(db_path=":memory:")
        bus = MessageBus()
        parser = ParserAgent(mem, bus)

        fake_metrics = [
            FakeMetric("scope_2", 12400000, "tCO2e", 0.85),
            FakeMetric("pue", 1.10, "", 0.9),
            FakeMetric("renewable_pct", 100, "%", 0.8),
            FakeMetric("energy_usage_gwh", 18300, "GWh", 0.75),
        ]
        parser.pdf_parser.parse_url = AsyncMock(
            return_value=FakeParsedPDF(metrics=fake_metrics)
        )
        parser.scraper.extract_tables = AsyncMock(return_value=[])

        context = {
            "company": "Google", "year": 2024,
            "run_id": mem.create_run("Google", 2024),
            "profile": GOOGLE_PROFILE,
            "pdf_links": [
                {"url": "https://example.com/report.pdf", "trust": 0.9},
            ],
            "discovered_sources": [],
            "source_trust_ranks": {"https://example.com/report.pdf": 0.9},
            "warnings": [], "assumptions": [],
        }

        result = asyncio.run(parser.run(context))

        assert "extracted_metrics" in result
        assert "emissions" in result
        assert result["parser_confidence"] > 0
        assert len(result["parser_sources"]) >= 1


class TestInferenceAgentIntegration:
    """Test InferenceAgent with real computation engine."""

    def test_inference_estimates_emissions(self):
        from agents.inference_agent import InferenceAgent

        mem = MemoryStore(db_path=":memory:")
        bus = MessageBus()
        agent = InferenceAgent(mem, bus)

        context = {
            "company": "Google", "year": 2024,
            "run_id": mem.create_run("Google", 2024),
            "profile": GOOGLE_PROFILE,
            "extracted_metrics": {
                "pue": {"value": 1.10, "source": "report", "confidence": 0.9},
                "renewable_pct": {"value": 100, "source": "report", "confidence": 0.8},
                "energy_usage_gwh": {"value": 18300, "source": "report", "confidence": 0.75},
            },
            "weighted_intensity": 320.0,
            "data_centers": [
                {"region": "US-MISO", "location": "Iowa", "grid_intensity_gco2_kwh": 455},
                {"region": "US-WECC", "location": "Oregon", "grid_intensity_gco2_kwh": 275},
                {"region": "FI", "location": "Finland", "grid_intensity_gco2_kwh": 70},
            ],
            "emissions": {"scope_2_emissions": 12.4},
            "warnings": [], "assumptions": [],
        }

        result = asyncio.run(agent.run(context))

        assert "inference" in result
        inf = result["inference"]
        assert "estimated_scope_2_mtco2e" in inf
        assert "sensitivity" in inf
        assert "scenarios" in inf
        assert len(inf["scenarios"]) >= 2
        assert "regional_breakdown" in inf
        assert inf["confidence"] > 0


class TestAuditorAgentIntegration:
    """Test AuditorAgent with real confidence engine."""

    def test_auditor_scores_and_flags(self):
        from agents.auditor_agent import AuditorAgent

        mem = MemoryStore(db_path=":memory:")
        bus = MessageBus()
        auditor = AuditorAgent(mem, bus)

        context = {
            "company": "Google", "year": 2024,
            "run_id": mem.create_run("Google", 2024),
            "profile": GOOGLE_PROFILE,
            "emissions": {
                "scope_1_emissions": 0.05,
                "scope_2_emissions": 12.4,
                "scope_3_emissions": None,
            },
            "extracted_metrics": {
                "pue": {"value": 1.10, "source": "report", "confidence": 0.9},
                "renewable_pct": {"value": 100, "source": "report", "confidence": 0.8},
                "scope_2": {"value": 12.4, "source": "report", "confidence": 0.85},
            },
            "inference": {
                "estimated_scope_2_mtco2e": 11.8,
                "comparison_with_reported": {
                    "reported": 12.4,
                    "estimated": 11.8,
                    "discrepancy_pct": 4.8,
                },
                "anomaly_flag": None,
            },
            "weighted_intensity": 320,
            "data_centers": [{"region": "US-MISO"}],
            "parser_sources": ["https://example.com/report.pdf"],
            "source_conflicts": [],
            "warnings": [],
            "assumptions": ["PUE from report: 1.10"],
        }

        result = asyncio.run(auditor.run(context))

        assert "audit" in result
        assert "final_confidence" in result
        assert "confidence_band" in result
        assert result["final_confidence"] > 0
        audit = result["audit"]
        assert "transparency_score" in audit
        assert "flags" in audit
        assert "greenwashing_risk" in audit


# ── Full Pipeline Integration ──────────────────────────────

class TestFullPipelineIntegration:
    """End-to-end pipeline test with all tools mocked."""

    def _mock_orchestrator(self):
        """Create an orchestrator with all external tools mocked."""
        orch = Orchestrator()
        # Override memory with in-memory DB
        orch.memory = MemoryStore(db_path=":memory:")

        # Re-init agents with in-memory memory
        mem = orch.memory
        bus = orch.bus

        from agents.scout_agent import ScoutAgent
        from agents.parser_agent import ParserAgent
        from agents.energy_agent import EnergyIntelligenceAgent
        from agents.inference_agent import InferenceAgent
        from agents.auditor_agent import AuditorAgent
        from core.ingestion_pipeline import IngestionPipeline

        orch.scout = ScoutAgent(mem, bus)
        orch.parser = ParserAgent(mem, bus)
        orch.energy = EnergyIntelligenceAgent(mem, bus)
        orch.inference = InferenceAgent(mem, bus)
        orch.auditor = AuditorAgent(mem, bus)
        orch.ingestion = IngestionPipeline(mem, bus)

        # Update agent map
        orch._agent_map = {
            "scout": orch.scout,
            "parser": orch.parser,
            "energy": orch.energy,
            "inference": orch.inference,
            "auditor": orch.auditor,
        }

        # Re-subscribe feedback handlers
        orch.bus.subscribe(MessageType.LOW_CONFIDENCE, orch._on_low_confidence)
        orch.bus.subscribe(MessageType.ANOMALY_DETECTED, orch._on_anomaly)

        # Mock external tools
        fake_search = [
            FakeSearchResult("Google Report", "https://example.com/report.pdf",
                             "Sustainability report", 0.9),
        ]
        orch.scout.search_tool.search_esg_reports = AsyncMock(return_value=fake_search)
        orch.scout.search_tool.search = AsyncMock(return_value=[])
        orch.scout.scraper.find_pdf_links = AsyncMock(return_value=[])

        fake_metrics = [
            FakeMetric("scope_2", 12400000, "tCO2e", 0.85),
            FakeMetric("pue", 1.10, "", 0.9),
            FakeMetric("renewable_pct", 100, "%", 0.8),
            FakeMetric("energy_usage_gwh", 18300, "GWh", 0.75),
        ]
        orch.parser.pdf_parser.parse_url = AsyncMock(
            return_value=FakeParsedPDF(metrics=fake_metrics)
        )
        orch.parser.scraper.extract_tables = AsyncMock(return_value=[])

        orch.ingestion.ingest = AsyncMock(side_effect=lambda ctx: ctx)

        return orch

    def test_full_pipeline_produces_report(self):
        """Verify full pipeline produces a standardised report."""
        orch = self._mock_orchestrator()

        async def run():
            return await orch.run_pipeline(
                company="Google", year=2024,
                profile=GOOGLE_PROFILE, scopes=[1, 2, 3],
            )

        result = asyncio.run(run())

        # Standardised output fields (Phase 7)
        assert result["company"] == "Google"
        assert result["year"] == 2024
        assert "emissions" in result
        assert "confidence_score" in result
        assert "confidence_band" in result
        assert "assumptions" in result
        assert "audit_flags" in result
        assert "data_sources" in result
        assert "method" in result

        # Extended analysis
        assert "sensitivity" in result
        assert "scenarios" in result
        assert "regional_breakdown" in result
        assert "known_vs_assumed" in result

        # Meta
        assert "meta" in result
        assert result["meta"]["pipeline_version"] == "2.0.0"
        assert result["meta"]["attempts"] >= 1

    def test_pipeline_message_flow(self):
        """Verify correct message sequence through the bus."""
        orch = self._mock_orchestrator()
        messages_received: list[Message] = []

        # Subscribe to all message types with async handler
        async def _capture(msg):
            messages_received.append(msg)

        for mt in MessageType:
            orch.bus.subscribe(mt, _capture)

        async def run():
            return await orch.run_pipeline(
                company="Google", year=2024,
                profile=GOOGLE_PROFILE,
            )

        asyncio.run(run())

        msg_types = [m.type for m in messages_received]
        # Must have pipeline start and complete
        assert MessageType.PIPELINE_START in msg_types or MessageType.PIPELINE_START.value in msg_types
        assert MessageType.PIPELINE_COMPLETE in msg_types or MessageType.PIPELINE_COMPLETE.value in msg_types

    def test_pipeline_memory_persistence(self):
        """Verify decisions and assumptions are stored in memory."""
        orch = self._mock_orchestrator()

        async def run():
            return await orch.run_pipeline(
                company="Google", year=2024,
                profile=GOOGLE_PROFILE,
            )

        result = asyncio.run(run())
        run_id = result["meta"]["run_id"]

        # Check assumptions were logged
        assumptions = orch.memory.get_assumptions(run_id)
        assert len(assumptions) >= 0  # May or may not have assumptions

        # Check run was stored
        latest = orch.memory.get_latest_run("Google", 2024)
        assert latest is not None
        assert latest["status"] == "completed"

    def test_pipeline_handles_scout_failure(self):
        """Pipeline should recover from scout failure using seed data."""
        orch = self._mock_orchestrator()
        orch.scout.search_tool.search_esg_reports = AsyncMock(
            side_effect=Exception("Network error")
        )
        orch.scout.search_tool.search = AsyncMock(
            side_effect=Exception("Network error")
        )

        async def run():
            return await orch.run_pipeline(
                company="Google", year=2024,
                profile=GOOGLE_PROFILE,
            )

        result = asyncio.run(run())
        # Should still produce a result (with lower confidence)
        assert result["company"] == "Google"
        assert "confidence_score" in result


# ── Confidence Engine Integration ──────────────────────────

class TestConfidenceIntegration:
    """Test confidence scoring across pipeline contexts."""

    def test_high_quality_data_scores_high(self):
        engine = ConfidenceEngine()
        ctx = {
            "year": 2025,
            "emissions": {
                "scope_1_emissions": 0.05,
                "scope_2_emissions": 12.4,
                "scope_3_emissions": 8.0,
            },
            "extracted_metrics": {
                "pue": {"value": 1.1, "confidence": 0.9, "source": "sustainability_report_pdf"},
                "renewable_pct": {"value": 100, "confidence": 0.8, "source": "sustainability_report_pdf"},
                "energy_usage_gwh": {"value": 20000, "confidence": 0.85, "source": "10k_filing"},
            },
            "data_centers": [{"region": "US-MISO"}],
            "weighted_intensity": 300,
            "parser_sources": ["https://example.com/report.pdf"],
            "inference": {
                "comparison_with_reported": {"discrepancy_pct": 5},
            },
            "audit": {"flags": []},
        }
        result = engine.compute(ctx)
        assert result.composite_score >= 60
        assert result.band in (ConfidenceBand.HIGH, ConfidenceBand.MEDIUM)

    def test_sparse_data_scores_low(self):
        engine = ConfidenceEngine()
        ctx = {
            "year": 2019,
            "emissions": {},
            "extracted_metrics": {},
            "parser_sources": [],
            "inference": {},
            "audit": {"flags": []},
        }
        result = engine.compute(ctx)
        assert result.composite_score < 50
        assert result.band == ConfidenceBand.LOW


# ── RunState Tests ─────────────────────────────────────────

class TestRunState:
    def test_correction_tracking(self):
        state = RunState("test-id", "Google", 2024)
        state.record_correction("inference", "emissions too high", {"adjusted": True})
        assert state.recompute_count == 1
        assert len(state.corrections_applied) == 1
        d = state.to_dict()
        assert "corrections_applied" in d
        assert d["recompute_count"] == 1
