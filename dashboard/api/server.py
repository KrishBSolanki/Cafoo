"""
CarbonEmit Dashboard API — FastAPI backend serving analysis results.

Endpoints:
  GET  /api/companies         — list configured companies
  POST /api/analyze           — run single company analysis
  POST /api/batch             — run batch analysis
  GET  /api/reports           — list saved reports
  GET  /api/reports/{file}    — get a specific report
  GET  /                      — serve dashboard UI
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

app = FastAPI(
    title="CarbonEmit API",
    description="Multi-Agent Carbon Intelligence System",
    version="1.0.0",
)

# Paths
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DASHBOARD_DIR = PROJECT_ROOT / "dashboard"
REPORTS_DIR = PROJECT_ROOT / "data" / "reports"
CONFIG_DIR = PROJECT_ROOT / "config"

# Mount static files
if (DASHBOARD_DIR / "css").exists():
    app.mount("/css", StaticFiles(directory=str(DASHBOARD_DIR / "css")), name="css")
if (DASHBOARD_DIR / "js").exists():
    app.mount("/js", StaticFiles(directory=str(DASHBOARD_DIR / "js")), name="js")


class AnalyzeRequest(BaseModel):
    company: str
    year: int
    scopes: list[int] = [1, 2, 3]


class BatchRequest(BaseModel):
    year: int
    companies: Optional[list[str]] = None


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    """Serve the main dashboard HTML."""
    index_path = DASHBOARD_DIR / "index.html"
    if index_path.exists():
        return HTMLResponse(content=index_path.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>Dashboard not found</h1>", status_code=404)


@app.get("/api/companies")
async def list_companies():
    """List all configured companies."""
    config_path = CONFIG_DIR / "companies.json"
    if not config_path.exists():
        return {"companies": []}
    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {"companies": data.get("companies", [])}


@app.post("/api/analyze")
async def analyze_company(req: AnalyzeRequest):
    """Run analysis pipeline for a single company."""
    from core.orchestrator import Orchestrator
    from config.settings import settings

    settings.ensure_directories()

    # Load company profile
    companies = _load_companies()
    profile = next((c for c in companies if c["name"].lower() == req.company.lower()), None)
    if not profile:
        profile = {"name": req.company}

    try:
        orchestrator = Orchestrator()
        result = await orchestrator.run_pipeline(
            company=req.company, year=req.year,
            profile=profile, scopes=req.scopes
        )
        return JSONResponse(content=result)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/batch")
async def batch_analyze(req: BatchRequest):
    """Run batch analysis for multiple companies."""
    from core.orchestrator import Orchestrator
    from config.settings import settings

    settings.ensure_directories()
    all_companies = _load_companies()

    if req.companies:
        targets = [c for c in all_companies if c["name"] in req.companies]
    else:
        targets = all_companies

    if not targets:
        raise HTTPException(status_code=400, detail="No matching companies found")

    try:
        orchestrator = Orchestrator()
        results = await orchestrator.run_batch(targets, req.year)
        return JSONResponse(content={"results": results})
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/reports")
async def list_reports():
    """List all saved reports."""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    reports = []
    for f in sorted(REPORTS_DIR.glob("*.json"), reverse=True):
        try:
            with open(f, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            reports.append({
                "filename": f.name,
                "company": data.get("company", "Unknown"),
                "year": data.get("year"),
                "confidence": data.get("confidence_score", 0),
                "generated_at": data.get("meta", {}).get("generated_at", ""),
            })
        except Exception:
            reports.append({"filename": f.name, "error": "Could not parse"})
    return {"reports": reports}


@app.get("/api/reports/{filename}")
async def get_report(filename: str):
    """Get a specific report by filename."""
    filepath = REPORTS_DIR / filename
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Report not found")
    with open(filepath, "r", encoding="utf-8") as f:
        return JSONResponse(content=json.load(f))


@app.get("/api/demo")
async def demo_data():
    """Return demo data for dashboard preview without running pipeline."""
    return JSONResponse(content={
        "company": "Google",
        "year": 2024,
        "emissions": {
            "scope_1_reported": 0.05,
            "scope_2_reported": 12.4,
            "scope_3_reported": 8.75,
            "scope_2_estimated": 11.8,
            "unit": "MtCO2e"
        },
        "confidence_score": 78,
        "transparency_score": 72,
        "data_completeness": 75,
        "greenwashing_risk": "medium",
        "audit_flags": [
            {"code": "RENEWABLE_GRID_MISMATCH", "severity": "warning",
             "message": "Grid intensity conflicts with 100% renewable claim"},
            {"code": "MISSING_SCOPE_3_EMISSIONS", "severity": "warning",
             "message": "Scope 3 emissions data incomplete"},
        ],
        "regional_breakdown": {
            "Council Bluffs, Iowa": 2.1, "The Dalles, Oregon": 0.8,
            "Hamina, Finland": 0.3, "St. Ghislain, Belgium": 0.6,
            "Eemshaven, Netherlands": 0.9, "Singapore": 1.4,
            "Changhua, Taiwan": 1.8, "Lenoir, NC": 1.5,
        },
        "sensitivity": {
            "pue_+10%": 9.8, "grid_intensity_+10%": 10.1,
            "renewable_pct_+10%": -8.5, "power_draw_kw_+10%": 10.0
        },
        "scenarios": [
            {"name": "No Renewables", "emissions_mtco2e": 24.5, "delta_pct": 107.6},
            {"name": "100% Renewable", "emissions_mtco2e": 0.0, "delta_pct": -100.0},
            {"name": "Worst Case PUE", "emissions_mtco2e": 17.2, "delta_pct": 45.8},
            {"name": "Best Case PUE", "emissions_mtco2e": 11.2, "delta_pct": -5.1},
        ],
        "known_vs_assumed": {
            "known_facts": [
                "Reported Scope 2: 12.4 MtCO2e",
                "PUE: 1.10 (reported)", "Renewable: 100% (claimed)"
            ],
            "assumptions": [
                "Energy distributed equally across data centers",
                "Grid intensity from Ember/IEA static data"
            ],
            "data_gaps": ["Missing region-level energy breakdown"]
        },
        "data_sources": [
            "https://sustainability.google/reports/google-2024-environmental-report.pdf"
        ],
        "warnings": [],
    })


# Singleton orchestrator for run status tracking
_orchestrator_instance = None


def _get_orchestrator():
    global _orchestrator_instance
    if _orchestrator_instance is None:
        from core.orchestrator import Orchestrator
        _orchestrator_instance = Orchestrator()
    return _orchestrator_instance


@app.get("/api/runs")
async def get_active_runs():
    """Get status of all active pipeline runs."""
    try:
        orch = _get_orchestrator()
        return {"runs": orch.get_active_runs()}
    except Exception:
        return {"runs": []}


@app.get("/api/runs/{run_id}")
async def get_run_status(run_id: str):
    """Get status of a specific pipeline run."""
    orch = _get_orchestrator()
    state = orch.get_run_state(run_id)
    if not state:
        raise HTTPException(status_code=404, detail="Run not found or completed")
    return JSONResponse(content=state)


@app.get("/api/sample-output")
async def sample_output():
    """Return sample pipeline output for reference."""
    sample_path = PROJECT_ROOT / "data" / "sample_output.json"
    if sample_path.exists():
        with open(sample_path, "r", encoding="utf-8") as f:
            return JSONResponse(content=json.load(f))
    raise HTTPException(status_code=404, detail="Sample output not found")


@app.get("/api/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "version": "2.0.0",
        "components": {
            "memory": "ok",
            "message_bus": "ok",
            "agents": ["scout", "parser", "energy", "inference", "auditor"],
        },
    }


def _load_companies() -> list[dict]:
    config_path = CONFIG_DIR / "companies.json"
    if not config_path.exists():
        return []
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f).get("companies", [])
