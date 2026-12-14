# System Architecture (V1.0)

Reference: [Personal Investment Agent — 产品需求文档 (PRD) v1.2](https://docs.google.com/document/d/1K0IgSPZ8C5N1xXpB6eI7IoZT5rS7ZSOD5oLf9Uv5DiQ/edit?tab=t.0)

## Four-Layer Decoupled Architecture

1. **Deterministic Calculation & Dual Storage (`src/investment_agent/` + Supabase PostgreSQL + Google Sheets)**
   - All CSV parsing, transaction deduplication, cross-broker internal transfer detection, reconciliation, `Decimal` arithmetic, and P0–P4 conflict resolution live in pure, unit-tested Python.
   - Core relational history (`accounts`, `portfolio_snapshots`, `positions`, `tax_lots`, `transactions`, `cash_balances`, `market_prices`, `investment_theses`, `valuation_snapshots`, `recommendations`, `decision_logs`, `data_quality_logs`) resides in **Supabase PostgreSQL** (`supabase/migrations/20261127000001_v1_core_schema.sql`), portable to Google Cloud SQL.
   - Flexible IPS parameters, manual thesis/valuation inputs, and quick decision tracking live in the companion **Google Sheets** workbook (`docs/google_sheets_template.md`).
2. **Service / API Boundary & Interactive Dashboard (Phase 2 — Implemented)**
   - Stateless FastAPI REST API (`src/investment_agent/api/`) exposes deterministic Python engines and repository queries (`/api/v1/health`, `/api/v1/portfolio/overview`, `/api/v1/strategy/macro-dca`, `/api/v1/pdi/recommendations`, `/api/v1/pdi/pre-trade-challenge`, `/api/v1/decisions`) without storing broker credentials or auto-trading tools (`RECOMMEND_ONLY`).
   - Streamlit + Plotly interactive Dashboard (`src/investment_agent/dashboard/`) consumes the REST API over HTTP and uses client-side `@st.cache_data` + explicit refresh.
3. **Antigravity Skills Orchestration (`skill/`)**
   - `skill/` contains the intact Value Investing Agent Team research framework (`SKILL.md` + `references/`).
   - Used for deep-dive moat, earnings quality, capital allocation, multi-method valuation, contrarian edge, and investment memo workflows.
4. **Scheduled Automation & Email Briefing (Phase 2)**
   - GitHub Actions runs CI (`ruff` + `pytest`) today, and will drive the 06:00 PT daily market-close refresh, Data Quality check, and Email/Gmail briefing in Phase 2.

## P0–P4 Deterministic Conflict Resolution Matrix (PRD §4.2)

- **P0 (Highest) — Data Quality Gate**: Any critical failure (empty portfolio, missing quantity/cost basis, position or cash reconciliation mismatch, tax lot mismatch, stale market price > 1 trading day, or transaction ID conflict) immediately **blocks formal buy/sell recommendations**.
- **P1 — IPS Hard Constraints**: Confirmed concentration caps, cash floors, and hard prohibitions (`RECOMMEND_ONLY`, no auto-trading). Pending parameters (`PENDING_CONFIRMATION`, `blocking: false`) are surfaced as informational only.
- **P2 — Fundamental Thesis Validity**: Structural thesis invalidation blocks `Strong Buy` / `Accumulate`.
- **P3 — Valuation Margin of Safety**: Bear / Base / Bull anchors determine five-tier action.
- **P4 (Lowest) — Market Sentiment**: Auxiliary pacing and Pre-Trade Challenge trigger only; never overrides P1–P3.
