# 🌍 CarbonEmit — Multi-Agent Carbon Intelligence System

> A digital ESG investigator that questions, verifies, and explains — not just calculates.

CarbonEmit is a production-grade, multi-agent system that **estimates, monitors, and audits** the carbon footprint of global technology companies (Google, Microsoft, Amazon, Meta, Apple). It behaves as an autonomous investigative pipeline — discovering data, extracting metrics, computing emissions, and validating claims with full transparency.

---

## ⚡ Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Copy environment template
copy .env.example .env
# Edit .env with your API keys (optional — system works without them)

# 3. Run single company analysis
python main.py analyze --company Google --year 2024

# 4. Run batch analysis (all companies)
python main.py batch --year 2024

# 5. Start web dashboard
python main.py dashboard
# Open http://localhost:8000
```

---

## 🏗️ Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                     ORCHESTRATOR                                │
│                                                                 │
│  Scout ──► Parser ──► Energy ──► Inference ──► Auditor          │
│    ▲                                              │             │
│    └──────── RETRY if confidence < 70% ───────────┘             │
│    └──────── RETRY if anomaly detected ───────────┘             │
└─────────────────────────────────────────────────────────────────┘
```

### Agents

| Agent | Role | Tools Used |
|-------|------|------------|
| **Scout** | Discovers ESG reports, 10-K filings, sustainability pages | Web Search, Web Scraper |
| **Parser** | Extracts structured metrics from PDFs and HTML | PDF Parser, Web Scraper |
| **Energy** | Maps data centers → grid regions → carbon intensity | Geolocation, Carbon Intensity API |
| **Inference** | Calculates emissions with formula + sensitivity analysis | Computation Engine |
| **Auditor** | Cross-validates, scores transparency, flags greenwashing | All data sources |

### Core Formula

```
Carbon (tCO₂e) = Energy_MWh × Grid_Intensity (tCO₂/MWh) × (1 - Renewable%)
```

---

## 📊 Output

Every analysis produces:

1. **Structured JSON** — machine-readable report with all metrics
2. **Human-readable CLI output** — scores, flags, known vs assumed
3. **Web dashboard** — interactive visualization with charts
4. **Audit trail** — every decision, assumption, and data source logged

### Sample Output

```json
{
  "company": "Google",
  "year": 2024,
  "emissions": {
    "scope_2_reported": 12.4,
    "scope_2_estimated": 11.8,
    "unit": "MtCO2e"
  },
  "confidence_score": 78,
  "transparency_score": 72,
  "greenwashing_risk": "medium",
  "audit_flags": [
    {"code": "RENEWABLE_GRID_MISMATCH", "severity": "warning",
     "message": "Grid intensity conflicts with 100% renewable claim"}
  ],
  "known_vs_assumed": {
    "known_facts": ["Reported Scope 2: 12.4 MtCO2e", "PUE: 1.10"],
    "assumptions": ["Energy distributed equally across data centers"],
    "data_gaps": ["Missing region-level energy breakdown"]
  }
}
```

---

## 🧪 Uncertainty & Honesty

Every output includes:
- ✅ **Confidence Score** (0–100) — how reliable is this estimate?
- ✅ **Data Source Attribution** — where did each number come from?
- ✅ **Assumptions List** — what was assumed when data was missing?
- ✅ **Missing Data Warnings** — what couldn't be found?
- ✅ **Estimation Method** — reported / derived / modeled / assumed

**If data is incomplete, the system estimates with labeled uncertainty — never hallucinating.**

---

## 🔁 Agentic Behavior

- **Feedback loops**: If confidence < 70%, the Auditor triggers a re-run
- **Self-correction**: Anomalous results (far below/above baseline) trigger re-analysis
- **Multi-source conflict resolution**: When sources disagree, the system ranks by reliability tier
- **Temporal tracking**: YoY emission trends stored and compared
- **Memory**: Past runs, decisions, and assumptions persist in SQLite

---

## 📁 Project Structure

```
CarbonEmit/
├── config/          # Settings, API keys, company registry
├── core/            # Base agent, orchestrator, memory, message bus
├── agents/          # Scout, Parser, Energy, Inference, Auditor
├── tools/           # Search, scraper, PDF parser, carbon API, geo
├── models/          # Pydantic data models
├── storage/         # Database adapters
├── dashboard/       # Web UI (HTML/CSS/JS) + FastAPI backend
├── data/            # Seed data, raw/processed data, reports
├── tests/           # Test suite
├── main.py          # CLI entry point
└── requirements.txt # Dependencies
```

---

## 🛠️ Configuration

### API Keys (Optional)

The system works without API keys using fallback mechanisms:

| API | Purpose | Fallback |
|-----|---------|----------|
| Tavily | Web search | DuckDuckGo HTML scraping |
| Electricity Maps | Real-time grid intensity | IEA/Ember static data |

### Adding New Companies

Edit `config/companies.json` to add companies:

```json
{
  "name": "YourCompany",
  "legal_name": "YourCompany Inc.",
  "ticker": "TICK",
  "sector": "Technology",
  "sustainability_url": "https://...",
  "known_data_center_regions": ["Location 1", "Location 2"],
  "reported_pue": 1.25,
  "reported_renewable_pct": 60
}
```

---

## 🧪 Testing

```bash
python -m pytest tests/ -v
```

---

## 📜 License

MIT License — see LICENSE file.
