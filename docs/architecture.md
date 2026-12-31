# System Architecture (PRD v1.6.1)

Reference: [Personal Investment Agent — PRD v1.6.1](https://docs.google.com/document/d/1K0IgSPZ8C5N1xXpB6eI7IoZT5rS7ZSOD5oLf9Uv5DiQ/edit?tab=t.1dworxekk97e)

## Dual-Track Decoupled Architecture

1. **Deterministic Calculation & Storage Layer (`src/investment_agent/` + Supabase PostgreSQL)**
   - All CSV / MCP / SnapTrade ingestion, transaction deduplication, cross-broker internal transfer detection, reconciliation, `Decimal` arithmetic, pure-deficit DCA routing, 52W drawdown SGOV shield, SEC Form 12b-25 checks, and P0–P3 / 4-state satellite gate live in pure, unit-tested Python.
   - Core relational history (`accounts`, `portfolio_snapshots`, `positions`, `tax_lots`, `transactions`, `cash_balances`, `market_prices`, `investment_theses`, `valuation_snapshots`, `recommendations`, `decision_logs`, `data_quality_logs`) resides in **Supabase PostgreSQL** (`supabase/migrations/20261127000001_v1_core_schema.sql`), portable to Google Cloud SQL.
   - `401(k)` accounts are excluded from strategy/PDI calculations; missing cost basis in tax-advantaged accounts is a non-blocking warning and broker NAV is carried forward on live price refresh.
   - Retired in PRD v1.6 to eliminate engineering maintenance tax (`SYS-01`): `api/`, `dashboard/`, `.github/workflows/record_decision.yml`, `outcomes.py`, `patterns.py`, `knowledge/lessons/`, FMP 5-point P/E, P4 technicals, and the tri-factor macro shield.
2. **AI Cognitive Research Layer (`skill/` + `knowledge/dossiers/`)**
   - `skill/SKILL.md` (v1.2.1) handles business tear-label classification (`SINGLE_ENGINE` / `DUAL_ENGINE` / `MULTI_ENGINE_CONGLOMERATE` / `LOSS_MAKING_FALLBACK`), cyclicality, dynamic window locking, `percentile_confidence` decoupling, absolute/cyclical guardrails, TTM OCF/FCF checkup, and Feynman Check.
   - Writes structured YAML Frontmatter into `knowledge/dossiers/<TICKER>.md` as a read-only contract consumed by the Python deterministic layer; never overrides P0/P1 or SEC Form 12b-25 circuit breakers.
3. **Scheduled Automation, Email Briefing & Google Sheets Dashboard (`.github/workflows/`)**
   - GitHub Actions runs CI (`ruff` + `pytest`), sends the read-only HTML briefing email via `.github/workflows/daily_briefing.yml` (Tue / Thu / Sun at 06:00 PT, optional `DASHBOARD_URL` CTA button), and pushes daily post-close mark-to-market tables to a private Google Sheet via `.github/workflows/daily_dashboard.yml` (Mon–Fri 21:45 UTC) + secret-authenticated Apps Script Webhook (`scripts/google_apps_script_dashboard.gs`).
   - `sync-dashboard` stays strictly read-only against Supabase snapshots; daily history accumulates via date-keyed upsert in the Sheet's `History_NLV` tab.
   - All dossier and override changes are edited directly in Markdown/YAML and committed to Git.

## Lean Compound Knowledge & Safeguards (PRD v1.6.1)

- **Minimalist Git-Backed Knowledge (`knowledge/`, `src/investment_agent/knowledge/`)**:
  - `dossiers/<TICKER>.md`: Extended Frontmatter contract (`last_reviewed`, `valid_until`, `effective_window_start`, `window_locked_in_dossier`, `primary_gate_metric`, `percentile_confidence`, `buy_zone_price`, `business_cyclicality`, `circuit_breaker_flags`, `unfreeze_conditions`, `research_signal`).
  - `overrides.yaml`: Time-bounded (`TTL <= 180d`) overrides with mandatory invalidation triggers (never silences P0, P2 `INVALIDATED`, or `CIRCUIT_BREAKER_HOLD`).
  - `industries/`: Industry-First research tracks (`skill/industry/SKILL.md`).
- **Retirement Goal Tracker (`src/investment_agent/goal_tracker/`)**: 15-year `$2M` monthly-compounding projection and 3-lever sensitivity analysis (`simulate-goal`).
- **30-Day Observation Mode & Known Limitations**: Daily briefing enters observation mode when broker snapshots are >30 days stale. Systematic boundaries (`SYS-01` to `SYS-05`) are tracked in [`docs/known_limitations.md`](known_limitations.md).

## P0–P3 Deterministic Conflict Resolution & 6-State Satellite Lifecycle (PRD v1.8)

- **P0 (Highest) — Data Quality Gate**: Any critical failure (empty portfolio, missing quantity/cost basis in taxable accounts, reconciliation mismatch, stale market price > 1 trading day, or transaction ID conflict) immediately **blocks formal recommendations**.
- **P1 — Independent Hard-Constraint Alerts**: Single-stock `> 15%` **buy hard cap** (with a **15%–25% winner drift buffer** warning against blind CA taxable trims), sector cap, cash floor, and prohibited assets (`0%` red line) are emitted as independent `P1Alert` banners so they never overwrite satellite circuit breakers.
- **P2 / P3 — Node 3 Satellite 6-State Lifecycle (held + unheld Watchlist dossiers, strict priority)**:
  1. `CIRCUIT_BREAKER_HOLD` (SEC EDGAR Form 12b-25 `NT 10-K`/`NT 10-Q`, Dossier `circuit_breaker_flags`, or pending `unfreeze_conditions`)
  2. `EXIT_KILL_CRITERIA` (Kill Criteria triggered or `status=invalidated`; exits regardless of capital gains tax)
  3. `GRAY_DATA_MISSING` (missing/stale dossier `> 120d`, past `valid_until`, earlier than latest 10-K/10-Q, or missing `buy_zone_price` / `percentile_confidence`)
  4. `PROFIT_TAKE_TRIM` (bubble zone `>= P85` with `5Y IRR < RF + 2%`, or `> 25%` winner soft-cap above fair value; pair with `tax-switch-check` / LT lots)
  5. `YELLOW_ANTI_FOMO` (above P45 starter cap, starter band below 10% IRR hurdle, `LOW` confidence `< 12` quarters, `guidance_trend=CUT`, or `red_team_status=CONCERNS_UNRESOLVED`)
  6. `GREEN_STARTER` (`[P30, P45)` with `5Y IRR >= 10%`, 1/3 starter tranche) / `GREEN_BUY_ZONE` (`< P30` deep value, 3-tranche sizing toward 5%–7% target)
- **Advisory Industry Context (`industry-pulse`)**: Sector ETF relative strength vs `VOO`, peer profit-pool comparison, and 4-tier `trend_regime` are displayed strictly as non-blocking reference context and never alter satellite gates.
- **P3 — Core ETF Protection Law**: Broad Core ETFs (`VOO` / `QQQM` / `SCHD` / `VXUS`) are never trimmed on valuation; Danjuan PE bands (`VOO/QQQM`) and dividend-yield inverted price bands (`SCHD/VXUS`) are **100% display-only**. Monthly DCA routes strictly by underweight deficit, and SGOV deploys via `VOO` ATH drawdown target-cap anchoring (`-15%` → `3.5%`, `-20%` → `2.0%`, `-25%` → `0.5%` floor) with a FRED `HY OAS >= 6.5%` soft-brake warning.

