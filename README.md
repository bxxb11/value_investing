# Personal Investment Agent

A deterministic, recommend-only personal investment decision and portfolio management system built around [Personal Investment Agent — 产品需求文档 (PRD) v1.2](https://docs.google.com/document/d/1K0IgSPZ8C5N1xXpB6eI7IoZT5rS7ZSOD5oLf9Uv5DiQ/edit?tab=t.0).

> **Note on `skill/`:** The existing [skill/SKILL.md](skill/SKILL.md) and its `references/` framework remain completely intact and serve as the institutional value-investing research methodology reference.
>
> **Personal Investment Insights Reference（个人投资心得）:** See [docs/investment_insights_reference.md](docs/investment_insights_reference.md) for the structured index and project integration map of the live personal handbook [估值的艺术-公司估值方法手册](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.0) (covering valuation methods, 《投资心理学》 behavioral finance rules, Buffett / 5+2 research frameworks, and MCD/LLY/PLTR case studies), and [docs/investment_consensus_matrix.md](docs/investment_consensus_matrix.md) for the 10-book cross-school consensus matrix mapped to the P0–P4 decision engine.

## Current Scope Implemented (Phase 0 – Phase 2 + Robinhood Zero-CSV Sync)

- **Phase 0 — Foundation & Constitution**:
  - `config/investment_constitution.yaml` + Pydantic validator enforcing `RECOMMEND_ONLY` mode and keeping unconfirmed IPS thresholds (`PENDING_CONFIRMATION`, `blocking: false`) non-blocking.
  - Standard PostgreSQL 17 schema migration in `supabase/migrations/20261127000001_v1_core_schema.sql` (all 12 V1.0 tables, FK indexes, `numeric` precision, and RLS enabled) plus Data API exposure lockdown in `supabase/migrations/20261127000002_revoke_anon_authenticated_grants.sql`.
  - Companion Google Sheets template specification in `docs/google_sheets_template.md`.
- **Phase 1 — Portfolio Data, Reconciliation & P0 Data Quality Gate**:
  - **Fidelity & Robinhood CSV Parsers**: Positions (including cash/core money-market sweeps like `SPAXX**` and `CASH`) and transaction histories (including multi-line descriptions and accounting negatives).
  - **Zero-CSV Robinhood Read-Only MCP Layer**: `robinhood-readonly-mcp` stdio proxy (blocks all order/transfer/write tools at protocol level; compatible with both `robinhood-for-agents` Standard/Web modes and `robinhood-mcp`) + `sync-robinhood` pipeline pushing normalized, reconciled snapshots to Supabase ([docs/robinhood_mcp_setup.md](docs/robinhood_mcp_setup.md)).
  - **Transaction Deduplication & Internal Transfer Detection**: SHA-256 deterministic fingerprinting, `broker_tx_id` conflict detection, and cross-broker transfer exclusion from `net_external_contributions`.
  - **P0 Data Quality Gate**: Blocks formal recommendations (`DataQualityBlockedError`) on critical anomalies or stale prices (`> 1` trading day).
- **Phase 2 — Analytics, PDI Conflict Resolution, Daily Briefing & Web Service**:
  - Exact `Decimal` analytics (`XIRR`, `TWR`, `CAGR`, drawdown, IPS constraint checks).
  - Deterministic P0–P4 PDI decision engine, 5-question Pre-Trade Challenge, three-state decision journal, and `daily-briefing` supporting both CSV and `--source supabase` + live `yfinance` closing price refresh.
  - **Stateless REST API (`src/investment_agent/api/`)**: FastAPI `/api/v1/*` endpoints (`/health`, `/portfolio/overview`, `/strategy/macro-dca`, `/pdi/recommendations`, `/pdi/pre-trade-challenge`, `/decisions`) with OpenAPI `/docs`, strict `RECOMMEND_ONLY` posture, and optional `API_AUTH_TOKEN` header guard.
  - **Interactive Dashboard (`src/investment_agent/dashboard/`)**: Streamlit + Plotly 3-tab UI (Portfolio Overview & P0 DQ Gate, Macro Tri-Factor Thermometer & DCA Simulator, PDI Decision Center & Pre-Trade Challenge / Decision Journal).
- **Step A Allocation & Scheme 5+3 Fusion (Multi-Sleeve Routing + Tri-Factor SGOV Shield)**:
  - Zero-sell underweight Core ETF monthly DCA routing (`VOO / QQQM / SCHD / VXUS`) + `5/25` threshold rebalancing (`route-dca`, `check-rebalance`, `set-allocation`).
  - Live Macro Tri-Factor Thermometer (`macro-shield`, wired into `route-dca` & `daily-briefing`) monitoring FRED `BAA10Y` credit spread, live/Shiller `ECY` (`1/PE - DFII10`), `^VIX`, and `VOO` ATH drawdown to trigger T1 (40%) / T2 (55%) SGOV crisis deployment into underweight Core ETFs and gate SGOV refill until calm recovery (`DD > -5%` & `BAA10Y < 2.6%`).
- **PRD v1.5 Goal Tracker, P2 SEC Vigil & Lean Compound Knowledge**:
  - 15-year `$2M` monthly-compounding projection & 3-lever sensitivity (`simulate-goal`).
  - P2 120-day / SEC EDGAR quarterly FCF vigil, 30-day broker snapshot observation mode, and [`docs/known_limitations.md`](docs/known_limitations.md).
  - Lean Compound Knowledge (`knowledge/`): `overrides.yaml`, `ledger/`, `outcomes.jsonl`, `dossiers/`, `lessons/`, `industries/`, and companion skills [`skill/industry/SKILL.md`](skill/industry/SKILL.md) & [`skill/retrospective/SKILL.md`](skill/retrospective/SKILL.md).

## Quickstart

```bash
uv sync
uv run python -m investment_agent validate-constitution
uv run python -m investment_agent demo
uv run python -m investment_agent simulate-goal
uv run python -m investment_agent macro-shield
uv run python -m investment_agent route-dca
uv run python -m investment_agent daily-briefing --dry-run
uv run python -m investment_agent knowledge-status
uv run python -m investment_agent review-outcomes --offline
uv run python -m investment_agent detect-patterns
uv run python -m investment_agent record-decision --help
uv run python -m investment_agent sync-robinhood --help
uv run python -m investment_agent serve        # FastAPI REST API on http://127.0.0.1:8000 (/docs)
uv run python -m investment_agent dashboard    # Streamlit Dashboard on http://127.0.0.1:8501 (auto-starts API)
uv run ruff check src tests
uv run pytest -v
```
