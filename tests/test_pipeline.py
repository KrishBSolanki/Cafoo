"""
Tests for CarbonEmit — models, tools, agents, core modules, and pipeline.

Run with: python -m pytest tests/ -v
"""

import asyncio
import json
import pytest
from pathlib import Path


# ── Model Tests ────────────────────────────────────────────

class TestModels:
    """Test Pydantic data models."""

    def test_company_emissions_completeness(self):
        from models.company import CompanyEmissions
        e = CompanyEmissions(company_name="Google", reporting_year=2024,
                             scope_1_emissions=0.05, scope_2_emissions=12.4)
        assert not e.has_complete_scopes
        assert e.computed_total == pytest.approx(12.45)

    def test_company_emissions_full(self):
        from models.company import CompanyEmissions
        e = CompanyEmissions(company_name="Google", reporting_year=2024,
                             scope_1_emissions=0.05, scope_2_emissions=12.4,
                             scope_3_emissions=8.75)
        assert e.has_complete_scopes
        assert e.computed_total == pytest.approx(21.2)

    def test_datacenter_effective_intensity(self):
        from models.datacenter import DataCenter
        dc = DataCenter(company="Google", location="Iowa", region="US-MISO",
                        grid_intensity_gco2_kwh=455, renewable_percentage=100)
        assert dc.effective_intensity == pytest.approx(0.0)

        dc2 = DataCenter(company="Google", location="Iowa", region="US-MISO",
                         grid_intensity_gco2_kwh=455, renewable_percentage=0)
        assert dc2.effective_intensity == pytest.approx(455.0)

        dc3 = DataCenter(company="Google", location="Iowa", region="US-MISO",
                         grid_intensity_gco2_kwh=400, renewable_percentage=50)
        assert dc3.effective_intensity == pytest.approx(200.0)

    def test_formula_inputs_completeness(self):
        from models.inference_result import FormulaInputs
        fi = FormulaInputs()
        assert fi.completeness == 0.0

        fi2 = FormulaInputs(pue_source="reported", renewable_source="reported")
        assert fi2.completeness == pytest.approx(0.4)

    def test_audit_result_rating(self):
        from models.audit_result import AuditResult
        a = AuditResult(company="Test", year=2024,
                        transparency_score=85, confidence_score=80, data_completeness=75)
        assert a.overall_rating == "HIGH"

        b = AuditResult(company="Test", year=2024,
                        transparency_score=50, confidence_score=50, data_completeness=50)
        assert b.overall_rating == "LOW"

    def test_audit_critical_flags(self):
        from models.audit_result import AuditResult, AuditFlag, Severity
        a = AuditResult(company="Test", year=2024, flags=[
            AuditFlag(code="TEST", severity=Severity.CRITICAL, message="Critical issue"),
            AuditFlag(code="TEST2", severity=Severity.WARNING, message="Warning"),
        ])
        assert a.has_critical_issues
        assert len(a.critical_flags) == 1


# ── Tool Tests ─────────────────────────────────────────────

class TestTools:
    """Test tool components."""

    def test_geolocation_us_state(self):
        from tools.geolocation import GeolocationTool
        geo = GeolocationTool()
        result = geo.resolve("Council Bluffs, Iowa, US")
        assert result["zone"] == "US-MISO"
        assert result["confidence"] >= 0.85

    def test_geolocation_country(self):
        from tools.geolocation import GeolocationTool
        geo = GeolocationTool()
        result = geo.resolve("Hamina, Finland")
        assert result["zone"] == "FI"
        assert result["confidence"] >= 0.7

    def test_geolocation_fallback(self):
        from tools.geolocation import GeolocationTool
        geo = GeolocationTool()
        result = geo.resolve("Unknown Location XYZ")
        assert result["zone"] == "GLOBAL"
        assert result["confidence"] <= 0.4

    def test_geolocation_batch(self):
        from tools.geolocation import GeolocationTool
        geo = GeolocationTool()
        results = geo.resolve_batch(["Iowa, US", "Finland", "Singapore"])
        assert len(results) == 3
        assert all(r["zone"] != "" for r in results)

    def test_computation_engine_basic(self):
        from tools.computation_engine import ComputationEngine, EstimationInputs
        engine = ComputationEngine()
        inputs = EstimationInputs(
            energy_gwh=20000,  # 20,000 GWh
            pue=1.1,
            grid_intensity_gco2_kwh=400,
            renewable_pct=0,
        )
        result = engine.estimate(inputs)
        # 20,000 GWh = 20,000,000 MWh
        # 20,000,000 × 0.4 tCO2/MWh × 1.0 = 8,000,000 tCO2 = 8.0 MtCO2
        assert result.emissions_mtco2e == pytest.approx(8.0, rel=0.01)

    def test_computation_engine_with_renewables(self):
        from tools.computation_engine import ComputationEngine, EstimationInputs
        engine = ComputationEngine()
        inputs = EstimationInputs(
            energy_gwh=20000,
            pue=1.1,
            grid_intensity_gco2_kwh=400,
            renewable_pct=100,
        )
        result = engine.estimate(inputs)
        assert result.emissions_mtco2e == pytest.approx(0.0)

    def test_computation_sensitivity(self):
        from tools.computation_engine import ComputationEngine, EstimationInputs
        engine = ComputationEngine()
        inputs = EstimationInputs(
            energy_gwh=20000, pue=1.1,
            grid_intensity_gco2_kwh=400, renewable_pct=50,
        )
        sens = engine.sensitivity_analysis(inputs, vary_pct=10)
        assert "pue_+10%" in sens
        assert "grid_intensity_+10%" in sens

    def test_computation_scenarios(self):
        from tools.computation_engine import ComputationEngine, EstimationInputs
        engine = ComputationEngine()
        inputs = EstimationInputs(energy_gwh=20000, pue=1.1,
                                   grid_intensity_gco2_kwh=400, renewable_pct=50)
        scenarios = engine.scenario_simulation(inputs, [
            {"name": "No Renewables", "overrides": {"renewable_pct": 0}},
            {"name": "Full Renewable", "overrides": {"renewable_pct": 100}},
        ])
        assert len(scenarios) == 2
        assert scenarios[0]["emissions_mtco2e"] > scenarios[1]["emissions_mtco2e"]

    def test_carbon_intensity_static(self):
        from tools.carbon_intensity_api import CarbonIntensityTool
        tool = CarbonIntensityTool()
        result = tool._static_lookup("US-MISO")
        assert result.intensity == 455
        assert "static" in result.source.lower()

    def test_carbon_intensity_fallback(self):
        from tools.carbon_intensity_api import CarbonIntensityTool
        tool = CarbonIntensityTool()
        result = tool._static_lookup("UNKNOWN-ZONE")
        assert result.intensity == 436  # Global average
        assert result.zone == "GLOBAL"


# ── Confidence Engine Tests ────────────────────────────────

class TestConfidenceEngine:
    """Test the weighted confidence scoring system."""

    def test_confidence_high(self):
        from core.confidence_engine import ConfidenceEngine, ConfidenceBand
        engine = ConfidenceEngine()
        # Simulate a context with excellent data
        context = {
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
                "scope_1": {"value": 50000, "confidence": 0.8, "source": "sustainability_report_pdf"},
                "scope_2": {"value": 12400000, "confidence": 0.8, "source": "sustainability_report_pdf"},
                "scope_3": {"value": 8000000, "confidence": 0.7, "source": "sustainability_report_pdf"},
            },
            "data_centers": [{"region": "US-MISO"}],
            "weighted_intensity": 300,
            "parser_sources": [
                "https://example.com/report.pdf",
                "https://example.com/10k.pdf",
            ],
            "inference": {
                "comparison_with_reported": {
                    "reported": 12.4,
                    "estimated": 11.8,
                    "discrepancy_pct": 4.8,
                },
            },
            "audit": {"flags": []},
        }
        result = engine.compute(context)
        assert result.composite_score >= 70
        assert result.band in (ConfidenceBand.HIGH, ConfidenceBand.MEDIUM)

    def test_confidence_low(self):
        from core.confidence_engine import ConfidenceEngine, ConfidenceBand
        engine = ConfidenceEngine()
        # Simulate sparse data
        context = {
            "year": 2020,
            "emissions": {},
            "extracted_metrics": {},
            "parser_sources": [],
            "inference": {},
            "audit": {"flags": []},
        }
        result = engine.compute(context)
        assert result.composite_score < 50
        assert result.band == ConfidenceBand.LOW

    def test_confidence_with_penalties(self):
        from core.confidence_engine import ConfidenceEngine
        engine = ConfidenceEngine()
        context = {
            "year": 2025,
            "emissions": {"scope_2_emissions": 12.0},
            "extracted_metrics": {"scope_2": {"value": 12, "confidence": 0.8, "source": "test"}},
            "data_centers": [{"region": "US-PJM"}],
            "weighted_intensity": 380,
            "parser_sources": ["https://example.com/report.pdf"],
            "inference": {
                "anomaly_flag": "SUSPICIOUSLY_LOW",
                "comparison_with_reported": {"discrepancy_pct": 5},
            },
            "audit": {
                "flags": [
                    {"severity": "critical", "code": "TEST"},
                    {"severity": "critical", "code": "TEST2"},
                ],
            },
        }
        result = engine.compute(context)
        assert len(result.penalties) >= 1
        assert result.composite_score < 70  # Penalized

    def test_confidence_band_classification(self):
        from core.confidence_engine import ConfidenceEngine, ConfidenceBand
        assert ConfidenceEngine.classify(90) == ConfidenceBand.HIGH
        assert ConfidenceEngine.classify(65) == ConfidenceBand.MEDIUM
        assert ConfidenceEngine.classify(30) == ConfidenceBand.LOW


# ── Normalization Layer Tests ──────────────────────────────

class TestNormalizationLayer:
    """Test unit conversion and normalization."""

    def test_emissions_mtco2e_passthrough(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        result = nl.normalize_emissions(12.5, "MtCO2e")
        assert result.normalized_value == pytest.approx(12.5)
        assert result.canonical_unit == "MtCO2e"

    def test_emissions_tonnes_to_mt(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        result = nl.normalize_emissions(12_000_000, "tonnes")
        assert result.normalized_value == pytest.approx(12.0)

    def test_emissions_kt_to_mt(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        result = nl.normalize_emissions(5000, "ktCO2e")
        assert result.normalized_value == pytest.approx(5.0)

    def test_energy_gwh_passthrough(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        result = nl.normalize_energy(20000, "GWh")
        assert result.normalized_value == pytest.approx(20000)

    def test_energy_twh_to_gwh(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        result = nl.normalize_energy(20, "TWh")
        assert result.normalized_value == pytest.approx(20000)

    def test_energy_mwh_to_gwh(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        result = nl.normalize_energy(5_000_000, "MWh")
        assert result.normalized_value == pytest.approx(5000)

    def test_intensity_passthrough(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        result = nl.normalize_intensity(400, "gCO2/kWh")
        assert result.normalized_value == pytest.approx(400)

    def test_out_of_range_detection(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        result = nl.normalize_emissions(99999, "MtCO2e")
        assert not result.in_range
        assert result.warning is not None

    def test_context_normalization(self):
        from core.normalization_layer import NormalizationLayer
        nl = NormalizationLayer()
        context = {
            "extracted_metrics": {
                "scope_2": {"value": 12000, "unit": "ktCO2e", "confidence": 0.8},
                "pue": {"value": 1.1, "unit": "", "confidence": 0.9},
            },
            "emissions": {},
        }
        result = nl.normalize_context(context)
        # Should have been converted from ktCO2e to MtCO2e
        assert result["extracted_metrics"]["scope_2"]["unit"] == "MtCO2e"
        assert result["extracted_metrics"]["scope_2"]["value"] == pytest.approx(12.0)
        assert "normalization_log" in result

    def test_unit_detection(self):
        from core.normalization_layer import NormalizationLayer
        assert NormalizationLayer.detect_unit("total of 12.5 MtCO2e") == "MtCO2e"
        assert NormalizationLayer.detect_unit("energy: 20,000 GWh") == "GWh"
        assert NormalizationLayer.detect_unit("no unit here") is None


# ── Memory Tests ───────────────────────────────────────────

class TestMemory:
    """Test persistent memory store."""

    def test_working_memory(self):
        from core.memory import MemoryStore
        mem = MemoryStore(db_path=":memory:")
        mem.set("key1", {"data": "test"})
        assert mem.get("key1") == {"data": "test"}
        assert mem.get("missing") is None
        assert mem.get("missing", "default") == "default"

    def test_pipeline_run(self):
        from core.memory import MemoryStore
        mem = MemoryStore(db_path=":memory:")
        run_id = mem.create_run("Google", 2024)
        assert run_id is not None

        mem.update_run(run_id, status="completed", final_confidence=78.5)
        latest = mem.get_latest_run("Google", 2024)
        assert latest is not None
        assert latest["status"] == "completed"

    def test_assumptions_tracking(self):
        from core.memory import MemoryStore
        mem = MemoryStore(db_path=":memory:")
        run_id = mem.create_run("Test", 2024)
        mem.log_assumption(run_id, "test_agent", "PUE assumed as 1.2",
                           basis="Industry average", impact="±15% on scope 2")
        assumptions = mem.get_assumptions(run_id)
        assert len(assumptions) == 1
        assert assumptions[0]["assumption"] == "PUE assumed as 1.2"

    def test_temporal_data(self):
        from core.memory import MemoryStore
        mem = MemoryStore(db_path=":memory:")
        mem.store_temporal("Google", 2022, "scope_2", 10.5, "MtCO2e", "report")
        mem.store_temporal("Google", 2023, "scope_2", 11.2, "MtCO2e", "report")
        data = mem.get_temporal("Google", "scope_2", years=5)
        assert len(data) == 2
        assert data[0]["year"] == 2023  # Most recent first

    def test_extracted_data_round_trip(self):
        from core.memory import MemoryStore
        mem = MemoryStore(db_path=":memory:")
        run_id = mem.create_run("TestCo", 2024)
        record_id = mem.store_extracted(
            run_id, "scout", "discovered_sources",
            {"sources": [{"url": "https://example.com"}]},
            source_url="https://example.com", confidence=0.8,
        )
        assert record_id is not None
        records = mem.get_extracted(run_id, "discovered_sources")
        assert len(records) == 1
        assert records[0]["data"]["sources"][0]["url"] == "https://example.com"


# ── Message Bus Tests ──────────────────────────────────────

class TestMessageBus:
    """Test inter-agent messaging."""

    def test_publish_subscribe(self):
        from core.message_bus import MessageBus, Message, MessageType

        bus = MessageBus()
        received = []

        async def handler(msg):
            received.append(msg)

        bus.subscribe(MessageType.DISCOVERY_RESULT, handler)

        async def run():
            await bus.publish(Message(
                type=MessageType.DISCOVERY_RESULT,
                source_agent="scout",
                payload={"count": 5},
            ))

        asyncio.run(run())
        assert len(received) == 1
        assert received[0].payload["count"] == 5

    def test_history(self):
        from core.message_bus import MessageBus, Message, MessageType

        bus = MessageBus()

        async def run():
            await bus.publish(Message(
                type=MessageType.PIPELINE_START,
                source_agent="orchestrator",
                correlation_id="run-123",
            ))
            await bus.publish(Message(
                type=MessageType.DISCOVERY_RESULT,
                source_agent="scout",
                correlation_id="run-123",
            ))

        asyncio.run(run())
        history = bus.get_history(correlation_id="run-123")
        assert len(history) == 2

    def test_feedback_loop_messages(self):
        from core.message_bus import MessageBus, Message, MessageType

        bus = MessageBus()
        feedback_received = []

        async def on_low_confidence(msg):
            feedback_received.append(msg)

        bus.subscribe(MessageType.LOW_CONFIDENCE, on_low_confidence)

        async def run():
            await bus.publish(Message(
                type=MessageType.LOW_CONFIDENCE,
                source_agent="auditor",
                payload={
                    "confidence": 45,
                    "threshold": 70,
                    "recommended_retry_stage": "scout",
                },
                correlation_id="run-456",
            ))

        asyncio.run(run())
        assert len(feedback_received) == 1
        assert feedback_received[0].payload["recommended_retry_stage"] == "scout"


# ── Carbon Intensity Tool Tests ────────────────────────────

class TestCarbonIntensityTool:
    """Test the carbon intensity API tool."""

    def test_static_lookup_known_zone(self):
        from tools.carbon_intensity_api import CarbonIntensityTool
        tool = CarbonIntensityTool()
        result = tool._static_lookup("US-WECC")
        assert result.intensity == 275
        assert result.zone == "US-WECC"

    def test_static_lookup_unknown_zone(self):
        from tools.carbon_intensity_api import CarbonIntensityTool
        tool = CarbonIntensityTool()
        result = tool._static_lookup("MARS-1")
        assert result.zone == "GLOBAL"
        assert result.intensity == 436

    def test_async_get_intensity(self):
        from tools.carbon_intensity_api import CarbonIntensityTool

        tool = CarbonIntensityTool()

        async def run():
            result = await tool.get_intensity("FI")
            assert result.intensity == 70
            assert result.zone == "FI"

        asyncio.run(run())


# ── Config Tests ───────────────────────────────────────────

class TestConfig:
    """Test configuration loading."""

    def test_companies_json(self):
        config_path = Path(__file__).parent.parent / "config" / "companies.json"
        assert config_path.exists(), "companies.json must exist"
        with open(config_path) as f:
            data = json.load(f)
        companies = data.get("companies", [])
        assert len(companies) >= 4
        names = [c["name"] for c in companies]
        assert "Google" in names
        assert "Microsoft" in names

    def test_seed_data_exists(self):
        seed_dir = Path(__file__).parent.parent / "data" / "seed"
        assert (seed_dir / "grid_regions.json").exists()
        assert (seed_dir / "industry_baselines.json").exists()
        assert (seed_dir / "emission_factors.json").exists()

    def test_industry_baselines_structure(self):
        seed_dir = Path(__file__).parent.parent / "data" / "seed"
        with open(seed_dir / "industry_baselines.json") as f:
            data = json.load(f)
        assert "hyperscale_tech" in data
        ht = data["hyperscale_tech"]
        assert "scope_2_range_mtco2e" in ht
        assert "energy_usage_gwh_range" in ht

    def test_grid_regions_structure(self):
        seed_dir = Path(__file__).parent.parent / "data" / "seed"
        with open(seed_dir / "grid_regions.json") as f:
            data = json.load(f)
        assert "US-MISO" in data
        assert "GLOBAL" in data
        assert data["US-MISO"]["gco2_kwh"] == 455


# ── Integration Smoke Test ─────────────────────────────────

class TestIntegrationSmoke:
    """Smoke tests for agent + orchestrator wiring (no network calls)."""

    def test_orchestrator_initializes(self):
        from core.orchestrator import Orchestrator
        orch = Orchestrator()
        assert orch.scout is not None
        assert orch.parser is not None
        assert orch.energy is not None
        assert orch.inference is not None
        assert orch.auditor is not None
        assert orch.ingestion is not None
        assert orch.confidence_engine is not None

    def test_run_state_tracking(self):
        from core.orchestrator import RunState, PipelineStage
        state = RunState("test-id", "Google", 2024)
        assert state.stage == PipelineStage.INIT
        assert state.attempt == 0

        state.enter_stage(PipelineStage.SCOUT)
        assert state.stage == PipelineStage.SCOUT
        assert len(state.stage_history) == 1

        state.enter_stage(PipelineStage.PARSER)
        assert len(state.stage_history) == 2

        d = state.to_dict()
        assert d["run_id"] == "test-id"
        assert d["company"] == "Google"

    def test_pipeline_stage_enum(self):
        from core.orchestrator import PipelineStage
        assert PipelineStage.SCOUT.value == "scout"
        assert PipelineStage.FEEDBACK.value == "feedback"
        assert PipelineStage.COMPLETE.value == "complete"
