/**
 * CarbonEmit Dashboard — Frontend Logic
 * Fetches data from the API and renders the interactive dashboard.
 */

const API_BASE = window.location.origin;

// ── State ──────────────────────────────────────────────────
let currentData = null;
let companies = [];

// ── Init ───────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', async () => {
    await loadCompanies();
    await loadDemoData();
    setupEventListeners();
});

async function loadCompanies() {
    try {
        const resp = await fetch(`${API_BASE}/api/companies`);
        const data = await resp.json();
        companies = data.companies || [];
        const select = document.getElementById('company-select');
        if (select) {
            companies.forEach(c => {
                const opt = document.createElement('option');
                opt.value = c.name;
                opt.textContent = c.name;
                select.appendChild(opt);
            });
        }
    } catch (e) {
        console.warn('Could not load companies:', e);
    }
}

async function loadDemoData() {
    try {
        const resp = await fetch(`${API_BASE}/api/demo`);
        currentData = await resp.json();
        renderDashboard(currentData);
    } catch (e) {
        console.warn('Demo data unavailable, using fallback');
        renderEmptyState();
    }
}

function setupEventListeners() {
    const analyzeBtn = document.getElementById('btn-analyze');
    if (analyzeBtn) {
        analyzeBtn.addEventListener('click', runAnalysis);
    }
    const demoBtn = document.getElementById('btn-demo');
    if (demoBtn) {
        demoBtn.addEventListener('click', loadDemoData);
    }
}

async function runAnalysis() {
    const company = document.getElementById('company-select')?.value;
    const year = parseInt(document.getElementById('year-input')?.value || '2024');

    if (!company) { alert('Please select a company'); return; }

    showLoading(true);

    try {
        const resp = await fetch(`${API_BASE}/api/analyze`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ company, year, scopes: [1, 2, 3] }),
        });

        if (!resp.ok) throw new Error(`API error: ${resp.status}`);
        currentData = await resp.json();
        renderDashboard(currentData);
    } catch (e) {
        alert(`Analysis failed: ${e.message}`);
    } finally {
        showLoading(false);
    }
}

// ── Rendering ──────────────────────────────────────────────
function renderDashboard(data) {
    renderHeader(data);
    renderScoreCards(data);
    renderEmissions(data);
    renderRegionalBreakdown(data);
    renderAuditFlags(data);
    renderKnownVsAssumed(data);
    renderSensitivity(data);
    renderScenarios(data);
    animateElements();
}

function renderHeader(data) {
    const el = document.getElementById('analysis-target');
    if (el) el.textContent = `${data.company} — ${data.year}`;
}

function renderScoreCards(data) {
    setScore('confidence-value', data.confidence_score, '/100');
    setScore('transparency-value', data.transparency_score, '/100');
    setScore('completeness-value', data.data_completeness, '%');

    const riskEl = document.getElementById('risk-value');
    if (riskEl) {
        const risk = (data.greenwashing_risk || 'unknown').toUpperCase();
        riskEl.textContent = risk;
        riskEl.className = 'score-card__value';

        const badge = document.getElementById('risk-badge');
        if (badge) {
            badge.textContent = risk;
            badge.className = 'score-card__badge ' +
                (risk === 'HIGH' ? 'badge--low' : risk === 'MEDIUM' ? 'badge--medium' : 'badge--high');
        }
    }
}

function setScore(id, value, suffix) {
    const el = document.getElementById(id);
    if (el) {
        animateCounter(el, 0, Math.round(value || 0), 1000);
    }
    const unitEl = document.getElementById(id + '-unit');
    if (unitEl) unitEl.textContent = suffix;
}

function animateCounter(el, start, end, duration) {
    const range = end - start;
    const startTime = performance.now();

    function update(currentTime) {
        const elapsed = currentTime - startTime;
        const progress = Math.min(elapsed / duration, 1);
        const eased = 1 - Math.pow(1 - progress, 3);
        el.textContent = Math.round(start + range * eased);
        if (progress < 1) requestAnimationFrame(update);
    }
    requestAnimationFrame(update);
}

function renderEmissions(data) {
    const container = document.getElementById('emissions-bars');
    if (!container) return;

    const em = data.emissions || {};
    const values = [
        { label: 'Scope 1 (Reported)', value: em.scope_1_reported, css: 'scope1' },
        { label: 'Scope 2 (Reported)', value: em.scope_2_reported, css: 'scope2' },
        { label: 'Scope 3 (Reported)', value: em.scope_3_reported, css: 'scope3' },
        { label: 'Scope 2 (Estimated)', value: em.scope_2_estimated, css: 'estimated' },
    ];

    const maxVal = Math.max(...values.map(v => v.value || 0), 1);

    container.innerHTML = values.map(v => {
        const val = v.value;
        const pct = val != null ? (val / maxVal * 100) : 0;
        const display = val != null ? val.toFixed(2) : 'N/A';
        return `
            <div class="emission-row">
                <span class="emission-row__label">${v.label}</span>
                <div class="emission-row__bar-bg">
                    <div class="emission-row__bar-fill emission-row__bar-fill--${v.css}"
                         style="width: 0%" data-target-width="${pct}%"></div>
                </div>
                <span class="emission-row__value">${display}</span>
            </div>`;
    }).join('');

    // Animate bars
    setTimeout(() => {
        container.querySelectorAll('.emission-row__bar-fill').forEach(bar => {
            bar.style.width = bar.dataset.targetWidth;
        });
    }, 100);
}

function renderRegionalBreakdown(data) {
    const container = document.getElementById('regional-breakdown');
    if (!container) return;

    const regions = data.regional_breakdown || {};
    const entries = Object.entries(regions).sort((a, b) => b[1] - a[1]);

    if (entries.length === 0) {
        container.innerHTML = '<div class="empty-state"><span class="empty-state__text">No regional data available</span></div>';
        return;
    }

    const maxVal = Math.max(...entries.map(e => e[1]), 0.01);

    container.innerHTML = '<div class="region-list">' + entries.map(([name, val]) => {
        const pct = (val / maxVal * 100).toFixed(0);
        const shortName = name.split(',')[0];
        return `
            <div class="region-item">
                <span class="region-item__name" title="${name}">${shortName}</span>
                <span class="region-item__value">${val.toFixed(2)}</span>
                <div class="region-item__bar">
                    <div class="region-item__bar-fill" style="width: ${pct}%"></div>
                </div>
            </div>`;
    }).join('') + '</div>';
}

function renderAuditFlags(data) {
    const container = document.getElementById('audit-flags');
    if (!container) return;

    const flags = data.audit_flags || [];
    if (flags.length === 0) {
        container.innerHTML = '<div class="empty-state"><span class="empty-state__icon">✅</span><span class="empty-state__text">No audit flags raised</span></div>';
        return;
    }

    const icons = { critical: '🔴', warning: '🟡', info: 'ℹ️' };
    container.innerHTML = '<div class="flags-list">' + flags.map(f => {
        const sev = f.severity || 'info';
        return `
            <div class="flag-item flag-item--${sev}">
                <span class="flag-item__icon">${icons[sev] || 'ℹ️'}</span>
                <div>
                    <div class="flag-item__text">${f.message}</div>
                    <div class="flag-item__code">${f.code || ''}</div>
                </div>
            </div>`;
    }).join('') + '</div>';
}

function renderKnownVsAssumed(data) {
    const container = document.getElementById('known-vs-assumed');
    if (!container) return;

    const kva = data.known_vs_assumed || {};
    let html = '';

    if (kva.known_facts?.length) {
        html += `<div class="kva-section">
            <div class="kva-section__title kva-section__title--known">✅ Known Facts</div>
            <ul class="kva-list">${kva.known_facts.map(i => `<li>${i}</li>`).join('')}</ul>
        </div>`;
    }
    if (kva.assumptions?.length) {
        html += `<div class="kva-section">
            <div class="kva-section__title kva-section__title--assumed">⚠️ Assumptions</div>
            <ul class="kva-list">${kva.assumptions.map(i => `<li>${i}</li>`).join('')}</ul>
        </div>`;
    }
    if (kva.data_gaps?.length) {
        html += `<div class="kva-section">
            <div class="kva-section__title kva-section__title--gaps">❌ Data Gaps</div>
            <ul class="kva-list">${kva.data_gaps.map(i => `<li>${i}</li>`).join('')}</ul>
        </div>`;
    }

    container.innerHTML = html || '<div class="empty-state"><span class="empty-state__text">No data</span></div>';
}

function renderSensitivity(data) {
    const container = document.getElementById('sensitivity-grid');
    if (!container) return;

    const sens = data.sensitivity || {};
    const entries = Object.entries(sens);

    if (entries.length === 0) {
        container.innerHTML = '<div class="empty-state"><span class="empty-state__text">No sensitivity data</span></div>';
        return;
    }

    container.innerHTML = entries.map(([param, impact]) => {
        const cls = impact >= 0 ? 'positive' : 'negative';
        const sign = impact >= 0 ? '+' : '';
        const label = param.replace(/_/g, ' ').replace(/\+/g, '+');
        return `
            <div class="sensitivity-item">
                <div class="sensitivity-item__param">${label}</div>
                <div class="sensitivity-item__impact sensitivity-item__impact--${cls}">${sign}${impact.toFixed(1)}%</div>
            </div>`;
    }).join('');
}

function renderScenarios(data) {
    const container = document.getElementById('scenarios-table');
    if (!container) return;

    const scenarios = data.scenarios || [];
    if (scenarios.length === 0) {
        container.innerHTML = '<div class="empty-state"><span class="empty-state__text">No scenarios</span></div>';
        return;
    }

    container.innerHTML = `
        <table class="scenario-table">
            <thead><tr><th>Scenario</th><th>Emissions (MtCO₂e)</th><th>Δ from Baseline</th></tr></thead>
            <tbody>
                ${scenarios.map(s => {
                    const cls = s.delta_pct >= 0 ? 'color:var(--accent-red)' : 'color:var(--accent-green)';
                    const sign = s.delta_pct >= 0 ? '+' : '';
                    return `<tr>
                        <td>${s.name}</td>
                        <td>${(s.emissions_mtco2e || 0).toFixed(2)}</td>
                        <td style="${cls};font-weight:700">${sign}${(s.delta_pct || 0).toFixed(1)}%</td>
                    </tr>`;
                }).join('')}
            </tbody>
        </table>`;
}

function renderEmptyState() {
    const grid = document.getElementById('dashboard-content');
    if (grid) {
        grid.innerHTML = `
            <div class="panel panel--full">
                <div class="empty-state">
                    <div class="empty-state__icon">🌍</div>
                    <div class="empty-state__text">Select a company and year, then click Analyze to begin.</div>
                </div>
            </div>`;
    }
}

// ── Utilities ──────────────────────────────────────────────
function showLoading(show) {
    const overlay = document.getElementById('loading-overlay');
    if (overlay) {
        overlay.classList.toggle('active', show);
    }
}

function animateElements() {
    document.querySelectorAll('.animate-in').forEach((el, i) => {
        el.style.animationDelay = `${i * 0.08}s`;
    });
}
