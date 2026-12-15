# Compound Knowledge Base (Lean v1.5)

**Scope:** Git-backed soft knowledge, decision ledger, and scoped overrides for `Personal Investment Agent`.

## Directory Layout
- `overrides.yaml`: Active scoped overrides (mandatory TTL <= 180 days + quantitative invalidation triggers; **never** suppresses P0 Data Quality or P2 `INVALIDATED`).
- `ledger/`:
  - `recommendations.jsonl`: Daily deduplicated PDI recommendation snapshots (`(as_of_date, symbol)`).
  - `decision_logs.jsonl`: Three-state user decisions (`executed_and_recorded`, `deferred_with_reminder`, `rejected_with_reason`).
- `dossiers/`: Per-ticker compounding research dossiers (`<TICKER>.md`, added/expanded in PR-4).
- `lessons/`: Distilled cross-ticker lesson cards (`<slug>.md`, added/expanded in PR-4).

## Governance Rules
1. GitHub Actions CI is strictly **read-only** (`--no-record-ledger`).
2. Overrides only suppress daily briefing noise while valid; objective P0–P4 actions are always computed first and never altered.
3. Any configuration change to `config/investment_constitution.yaml` is edited manually and tracked via native Git commits/reverts.
