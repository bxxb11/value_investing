# Personal Investment Agent

A deterministic, recommend-only personal investment decision and portfolio management system aligned with **PRD v1.6.1** and **Valuation Skill v1.2.1** (source doc: [Personal Investment Agent — 产品需求文档](https://docs.google.com/document/d/1K0IgSPZ8C5N1xXpB6eI7IoZT5rS7ZSOD5oLf9Uv5DiQ/edit?tab=t.1dworxekk97e)).

> **Cognitive Research Layer (`skill/`):** [skill/SKILL.md](skill/SKILL.md) (v1.2.1) and its `references/` implement the first-principles 3-node valuation & circuit-breaker framework (`run_mode`, single/dual-engine tear-label, dynamic window locking, `percentile_confidence` decoupling, absolute/cyclical guardrails, TTM OCF/FCF checkup, and Feynman Check).
>
> **Personal Investment Insights Reference（个人投资心得）:** See [docs/investment_insights_reference.md](docs/investment_insights_reference.md) for the structured index of the live handbook [估值的艺术-公司估值方法手册](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.0), and [docs/investment_consensus_matrix.md](docs/investment_consensus_matrix.md) for the 11-classic cross-school consensus matrix.

## Current Scope (PRD v1.8 — Implemented Baseline)

- **Foundation & Constitution**:
  - `config/investment_constitution.yaml` + Pydantic validator enforcing `RECOMMEND_ONLY` mode and keeping unconfirmed IPS thresholds (`PENDING_CONFIRMATION`, `blocking: false`) non-blocking.
  - PostgreSQL 17 schema migrations in `supabase/migrations/` (`numeric` precision, FK indexes, RLS enabled, and anon/authenticated grant lockdown).
  - Companion Google Sheets template specification in `docs/google_sheets_template.md`.
- **Portfolio Data, Multi-Broker Sync & P0 Data Quality Gate**:
  - **Fidelity & Robinhood CSV Parsers**, plus **Read-Only Robinhood MCP** (`robinhood-readonly-mcp` / `sync-robinhood`, see [docs/robinhood_mcp_setup.md](docs/robinhood_mcp_setup.md)) and **Read-Only SnapTrade Fidelity** ingestion with cross-broker Supabase merge.
  - Multi-account Roth IRA sync & per-account email breakdown with unrealized P&L (`$` and `%`); `401(k)` accounts are excluded from strategy/PDI calculations (missing cost basis treated as a non-blocking warning, broker NAV carried forward on live price refresh).
  - SHA-256 transaction deduplication, internal transfer exclusion, and **P0 Data Quality Gate** blocking formal recommendations on critical anomalies or stale prices (`> 1` trading day).
- **Step A Allocation (`80/5/15`), Hardened ATH SGOV Shield & Display-Only ETF Bands**:
  - Pure-deficit Core ETF monthly DCA routing (`VOO / QQQM / SCHD / VXUS`, zero-sell) + `5/25` threshold rebalancing (`route-dca`, `check-rebalance`, `set-allocation`).
  - `VOO` All-Time High (ATH) drawdown SGOV ladder with idempotent target-cap anchoring (`-15%` → `3.5%`, `-20%` → `2.0%`, `-25%` → `0.5%` floor) + FRED `HY OAS (BAMLH0A0HYM2 >= 6.5%)` credit-risk soft brake, routed strictly into underweight Core ETFs (`macro-shield`).
  - Display-only 4-Core-ETF valuation thermometer: `VOO/QQQM` (Danjuan PE percentile bands) + `SCHD/VXUS` (5–10Y dividend-yield inverted price bands).
- **Node 3 Deterministic PDI Engine (6-State Lifecycle + Watchlist Vigil)**:
  - **Core ETFs**: Protected from valuation-based Trim (`P3_CORE_ETF_HOLD`).
  - **Prohibited Leveraged/Thematic ETFs**: Independent P1 `EXIT_REVIEW` alert (`0%` red line).
  - **Satellite Equities (held + unheld `knowledge/dossiers/` watchlist)**: Locked 6-state lifecycle priority:
    1. `CIRCUIT_BREAKER_HOLD` (SEC EDGAR Form 12b-25 `NT 10-K`/`NT 10-Q` or Dossier `circuit_breaker_flags` / pending `unfreeze_conditions`)
    2. `EXIT_KILL_CRITERIA` (Kill Criteria triggered / `status=invalidated`; exits regardless of tax drag)
    3. `GRAY_DATA_MISSING` (missing/stale dossier `> 120d`, past `valid_until`, before latest 10-K/10-Q, or missing `buy_zone_price` / `percentile_confidence`)
    4. `PROFIT_TAKE_TRIM` (bubble zone `>= P85` with `5Y IRR < RF + 2%`, or `> 25%` winner soft-cap above fair value)
    5. `YELLOW_ANTI_FOMO` (above P45 starter cap, starter band below IRR hurdle, `LOW` confidence `< 12` quarters, `guidance_trend=CUT`, or `red_team_status=CONCERNS_UNRESOLVED`)
    6. `GREEN_STARTER` (P30–P45 with `5Y IRR >= 10%`, 1/3 starter tranche) / `GREEN_BUY_ZONE` (`< P30` deep value, 3-tranche sizing toward 5%–7% initial target)
  - P1 hard-constraint alerts separate the **15% buy hard cap** from the **15%–25% winner drift buffer** (avoiding blind CA taxable trims).
- **Layer 1 Research Harness, Industry Pulse MVP & Tax Switch Hurdle**:
  - `research-pack`: PIT 10Y valuations with **4-band dynamic price ranges** (`P20–P30` / `P30–P45` / `P50–P65` / `P85–P90`) + **5Y implied IRR**, ROIC/ROE, `Buyback - SBC`, and 3Y share-count trend.
  - `industry-pulse`: Free-source sector ETF relative strength vs `VOO`, 3–5 peer profit-pool table, and advisory 4-tier `trend_regime` (pure reference context, non-blocking).
  - `tax-report` & `tax-switch-check`: Robinhood YTD FIFO stock/option tax-saving plan + California Taxable (ST `46%` / LT `33%`) after-tax switch breakeven alpha checker.
- **Goal Tracker, Lean Compound Knowledge & Scheduled Delivery**:
  - 15-year `$2M` monthly-compounding projection & 3-lever sensitivity (`simulate-goal`).
  - Minimalist Git-backed `knowledge/` store: `dossiers/<TICKER>.md` + `overrides.yaml` (`TTL <= 180d`, never suppresses P0, `CIRCUIT_BREAKER_HOLD`, or `EXIT_KILL_CRITERIA`) + `industries/`.
  - Automated read-only HTML email briefing via `.github/workflows/daily_briefing.yml` (Tue / Thu / Sun at 06:00 PT) with P1 banners, Watchlist card, 4-ETF display-only bands, and optional `DASHBOARD_URL` link.
  - Zero-maintenance, mobile-first private **Google Sheets Dashboard** via `.github/workflows/daily_dashboard.yml` (Mon–Fri post-close) + Apps Script Webhook (`scripts/google_apps_script_dashboard.gs`, see [docs/google_sheets_dashboard_setup.md](docs/google_sheets_dashboard_setup.md)).
  - Known system boundaries are tracked in [`docs/known_limitations.md`](docs/known_limitations.md).

## Quickstart

```bash
uv sync
uv run python -m investment_agent validate-constitution
uv run python -m investment_agent validate-dossiers
uv run python -m investment_agent demo
uv run python -m investment_agent simulate-goal
uv run python -m investment_agent macro-shield
uv run python -m investment_agent route-dca
uv run python -m investment_agent industry-pulse XLY --peers MCD,SBUX,CMG,YUM
uv run python -m investment_agent tax-switch-check --sell MCD --buy NVDA --alpha 5 --price 300 --avg-cost 150 --qty 50
uv run python -m investment_agent daily-briefing --dry-run
uv run python -m investment_agent sync-dashboard --source csv --dry-run
uv run python -m investment_agent knowledge-status
uv run python -m investment_agent sync-robinhood --help
uv run ruff check src tests
uv run pytest -v
```

