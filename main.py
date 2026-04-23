"""
CarbonEmit — Multi-Agent Carbon Intelligence System
CLI entry point for running the analysis pipeline.

Usage:
    python main.py analyze --company Google --year 2024
    python main.py batch --year 2024
    python main.py dashboard
"""

import asyncio
import json
import sys
from pathlib import Path

import click
import structlog

# Configure structured logging
structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.dev.ConsoleRenderer(colors=True),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.PrintLoggerFactory(),
)

logger = structlog.get_logger(__name__)


def load_companies() -> list[dict]:
    """Load company profiles from config/companies.json."""
    config_path = Path(__file__).parent / "config" / "companies.json"
    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("companies", [])


def find_company(name: str, companies: list[dict]) -> dict | None:
    """Find a company by name (case-insensitive)."""
    for c in companies:
        if c["name"].lower() == name.lower():
            return c
    return None


@click.group()
@click.version_option(version="1.0.0", prog_name="CarbonEmit")
def cli():
    """🌍 CarbonEmit — Multi-Agent Carbon Intelligence System"""
    pass


@cli.command()
@click.option("--company", "-c", required=True, help="Company name (e.g., Google)")
@click.option("--year", "-y", required=True, type=int, help="Reporting year")
@click.option("--scopes", "-s", default="1,2,3", help="Comma-separated scopes (e.g., 1,2,3)")
def analyze(company: str, year: int, scopes: str):
    """Analyze carbon emissions for a single company."""
    from core.orchestrator import Orchestrator
    from config.settings import settings

    settings.ensure_directories()

    companies = load_companies()
    profile = find_company(company, companies)

    if not profile:
        logger.warning("company_not_in_config", company=company,
                        hint="Running with empty profile. Add to config/companies.json for better results.")
        profile = {"name": company}

    scope_list = [int(s.strip()) for s in scopes.split(",")]

    click.echo(f"\n{'='*60}")
    click.echo(f"  🌍 CarbonEmit Analysis Pipeline")
    click.echo(f"  Company: {company}")
    click.echo(f"  Year: {year}")
    click.echo(f"  Scopes: {scope_list}")
    click.echo(f"{'='*60}\n")

    orchestrator = Orchestrator()
    result = asyncio.run(orchestrator.run_pipeline(
        company=company, year=year, profile=profile, scopes=scope_list
    ))

    # Print summary
    _print_summary(result)


@cli.command()
@click.option("--year", "-y", required=True, type=int, help="Reporting year")
@click.option("--companies", "-c", default=None, help="Comma-separated company names (default: all)")
def batch(year: int, companies: str | None):
    """Run analysis for multiple companies."""
    from core.orchestrator import Orchestrator
    from config.settings import settings

    settings.ensure_directories()

    all_companies = load_companies()

    if companies:
        names = [n.strip() for n in companies.split(",")]
        targets = [c for c in all_companies if c["name"] in names]
    else:
        targets = all_companies

    click.echo(f"\n{'='*60}")
    click.echo(f"  🌍 CarbonEmit Batch Analysis")
    click.echo(f"  Year: {year}")
    click.echo(f"  Companies: {[c['name'] for c in targets]}")
    click.echo(f"{'='*60}\n")

    orchestrator = Orchestrator()
    results = asyncio.run(orchestrator.run_batch(targets, year))

    # Print ranking
    _print_ranking(results)


@cli.command()
@click.option("--host", default="0.0.0.0", help="Dashboard host")
@click.option("--port", default=8000, type=int, help="Dashboard port")
def dashboard(host: str, port: int):
    """Start the web dashboard."""
    import uvicorn
    click.echo(f"\n  🌐 Starting CarbonEmit Dashboard at http://{host}:{port}\n")
    uvicorn.run("dashboard.api.server:app", host=host, port=port, reload=True)


def _print_summary(result: dict) -> None:
    """Print a human-readable summary of analysis results."""
    click.echo(f"\n{'='*60}")
    click.echo(f"  📊 ANALYSIS RESULTS: {result.get('company', 'Unknown')}")
    click.echo(f"{'='*60}")

    emissions = result.get("emissions", {})
    click.echo(f"\n  📈 Emissions ({emissions.get('unit', 'MtCO2e')}):")
    for k in ["scope_1_reported", "scope_2_reported", "scope_3_reported", "scope_2_estimated"]:
        val = emissions.get(k)
        label = k.replace("_", " ").title()
        if val is not None:
            click.echo(f"     {label}: {val}")
        else:
            click.echo(f"     {label}: ⚠️ Not available")

    click.echo(f"\n  🎯 Scores:")
    click.echo(f"     Confidence:    {result.get('confidence_score', 0):.0f}/100")
    click.echo(f"     Transparency:  {result.get('transparency_score', 0):.0f}/100")
    click.echo(f"     Completeness:  {result.get('data_completeness', 0):.0f}/100")
    click.echo(f"     Greenwashing:  {result.get('greenwashing_risk', 'unknown').upper()}")

    flags = result.get("audit_flags", [])
    if flags:
        click.echo(f"\n  🚩 Audit Flags ({len(flags)}):")
        for f in flags:
            sev = f.get("severity", "info").upper()
            icon = "🔴" if sev == "CRITICAL" else "🟡" if sev == "WARNING" else "ℹ️"
            click.echo(f"     {icon} [{sev}] {f.get('message', '')}")

    kva = result.get("known_vs_assumed", {})
    known = kva.get("known_facts", [])
    assumed = kva.get("assumptions", [])
    gaps = kva.get("data_gaps", [])

    if known:
        click.echo(f"\n  ✅ Known Facts:")
        for item in known[:5]:
            click.echo(f"     • {item}")
    if assumed:
        click.echo(f"\n  ⚠️  Assumptions Made:")
        for item in assumed[:5]:
            click.echo(f"     • {item}")
    if gaps:
        click.echo(f"\n  ❌ Data Gaps:")
        for item in gaps[:5]:
            click.echo(f"     • {item}")

    click.echo(f"\n  📁 Full report saved to: data/reports/")
    click.echo(f"{'='*60}\n")


def _print_ranking(results: list[dict]) -> None:
    """Print company rankings by estimated emissions."""
    click.echo(f"\n{'='*60}")
    click.echo(f"  🏆 COMPANY RANKINGS")
    click.echo(f"{'='*60}\n")

    # Sort by estimated scope 2
    valid = [r for r in results if r.get("emissions", {}).get("scope_2_estimated")]
    valid.sort(key=lambda r: r["emissions"]["scope_2_estimated"], reverse=True)

    click.echo(f"  {'Rank':<6}{'Company':<15}{'Est. Scope 2':<15}{'Confidence':<12}{'Transparency':<14}{'Risk'}")
    click.echo(f"  {'─'*6}{'─'*15}{'─'*15}{'─'*12}{'─'*14}{'─'*10}")

    for i, r in enumerate(valid, 1):
        click.echo(
            f"  {i:<6}"
            f"{r.get('company', '?'):<15}"
            f"{r['emissions']['scope_2_estimated']:<15.4f}"
            f"{r.get('confidence_score', 0):<12.0f}"
            f"{r.get('transparency_score', 0):<14.0f}"
            f"{r.get('greenwashing_risk', '?')}"
        )

    failed = [r for r in results if r.get("status") == "failed"]
    if failed:
        click.echo(f"\n  ⚠️  Failed: {[r['company'] for r in failed]}")

    click.echo(f"\n  📁 Individual reports saved to: data/reports/")
    click.echo(f"{'='*60}\n")


if __name__ == "__main__":
    cli()
