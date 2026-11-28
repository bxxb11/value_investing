# Personal Investment Agent

A deterministic, recommend-only personal investment decision and portfolio management system built around [Personal Investment Agent — 产品需求文档 (PRD) v1.2](https://docs.google.com/document/d/1K0IgSPZ8C5N1xXpB6eI7IoZT5rS7ZSOD5oLf9Uv5DiQ/edit?tab=t.0).

> **Note on `skill/`:** The existing [skill/SKILL.md](skill/SKILL.md) and its `references/` framework remain completely intact and serve as the institutional value-investing research methodology reference.

## Current Scope Implemented (Phase 0 + Phase 1)

- **Phase 0 — Foundation & Constitution**:
  - `config/investment_constitution.yaml` + Pydantic validator enforcing `RECOMMEND_ONLY` mode and keeping unconfirmed IPS thresholds (`PENDING_CONFIRMATION`, `blocking: false`) non-blocking.
  - Standard PostgreSQL 17 schema migration in `supabase/migrations/20261127000001_v1_core_schema.sql` (all 12 V1.0 tables, FK indexes, `numeric` precision, and RLS enabled).
  - Companion Google Sheets template specification in `docs/google_sheets_template.md`.
- **Phase 1 — Portfolio Data, Reconciliation & P0 Data Quality Gate**:
  - **Fidelity & Robinhood CSV Parsers**: Positions (including cash/core money-market sweeps like `SPAXX**` and `CASH`) and transaction histories (including multi-line descriptions and accounting negatives).
  - **Transaction Deduplication**: SHA-256 deterministic fingerprinting plus `broker_tx_id` conflict detection.
  - **Internal Transfer Detection**: Matches cross-broker withdrawals and deposits (`Fidelity <-> Robinhood`) so internal transfers are excluded from `net_external_contributions`.
  - **Cross-Account Aggregation & Reconciliation**: Aggregates same-symbol holdings across brokers while preserving per-account `Position` and `TaxLot` records; validates position values, cash balances, and lot totals.
  - **P0 Data Quality Gate**: Blocks formal recommendations (`DataQualityBlockedError`) on critical anomalies or stale prices (`> 1` trading day).

## Quickstart

```bash
uv sync
uv run python -m investment_agent validate-constitution
uv run python -m investment_agent demo
uv run ruff check src tests
uv run pytest -v
```
