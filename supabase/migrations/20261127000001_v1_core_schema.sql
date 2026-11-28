-- Personal Investment Agent — V1.0 Core Schema (PostgreSQL 17 / Supabase)
-- Portable standard PostgreSQL DDL aligned with PRD v1.2 §5.1.
-- All monetary, quantity, and ratio columns use exact numeric types (never float).

-- 1. accounts
create table if not exists public.accounts (
    id bigint generated always as identity primary key,
    account_id text not null unique,
    broker text not null check (broker in ('fidelity', 'robinhood')),
    account_name text not null default '',
    account_type text not null default 'unknown' check (
        account_type in ('taxable', 'traditional_ira', 'roth_ira', 'rollover_ira', 'unknown')
    ),
    currency text not null default 'USD',
    is_active boolean not null default true,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists accounts_broker_idx on public.accounts (broker);

-- 2. portfolio_snapshots
create table if not exists public.portfolio_snapshots (
    id bigint generated always as identity primary key,
    as_of timestamptz not null,
    net_liquidation_value numeric(20, 4) not null,
    invested_value numeric(20, 4) not null,
    total_cash numeric(20, 4) not null,
    net_external_contributions numeric(20, 4) not null default 0,
    reconciliation_passed boolean not null,
    dq_status text not null check (dq_status in ('passed', 'warning', 'blocked')),
    broker_basis_dates jsonb not null default '{}'::jsonb,
    notes text not null default '',
    created_at timestamptz not null default now()
);

create index if not exists portfolio_snapshots_as_of_idx on public.portfolio_snapshots (as_of desc);
create index if not exists portfolio_snapshots_dq_status_idx on public.portfolio_snapshots (dq_status);

-- 3. positions
create table if not exists public.positions (
    id bigint generated always as identity primary key,
    snapshot_id bigint not null references public.portfolio_snapshots(id) on delete cascade,
    account_id text not null references public.accounts(account_id) on delete restrict,
    broker text not null check (broker in ('fidelity', 'robinhood')),
    account_type text not null default 'unknown',
    symbol text not null,
    asset_type text not null check (asset_type in ('equity', 'etf', 'mutual_fund', 'cash', 'option', 'other')),
    quantity numeric(20, 8) not null,
    average_cost numeric(20, 6),
    market_price numeric(20, 6),
    market_value numeric(20, 4) not null,
    unrealized_pnl numeric(20, 4),
    currency text not null default 'USD',
    as_of timestamptz not null,
    source text not null,
    created_at timestamptz not null default now()
);

create index if not exists positions_snapshot_id_idx on public.positions (snapshot_id);
create index if not exists positions_account_id_idx on public.positions (account_id);
create index if not exists positions_symbol_idx on public.positions (symbol);
create index if not exists positions_as_of_idx on public.positions (as_of desc);

-- 4. tax_lots
create table if not exists public.tax_lots (
    id bigint generated always as identity primary key,
    account_id text not null references public.accounts(account_id) on delete restrict,
    broker text not null check (broker in ('fidelity', 'robinhood')),
    symbol text not null,
    lot_id text not null,
    acquired_date date not null,
    original_quantity numeric(20, 8) not null,
    remaining_quantity numeric(20, 8) not null,
    cost_basis_per_share numeric(20, 6) not null,
    total_cost_basis numeric(20, 4) not null,
    currency text not null default 'USD',
    source text not null,
    as_of timestamptz not null,
    created_at timestamptz not null default now(),
    unique (account_id, symbol, lot_id)
);

create index if not exists tax_lots_account_id_idx on public.tax_lots (account_id);
create index if not exists tax_lots_symbol_idx on public.tax_lots (symbol);

-- 5. transactions
create table if not exists public.transactions (
    id bigint generated always as identity primary key,
    fingerprint text not null unique,
    account_id text not null references public.accounts(account_id) on delete restrict,
    broker text not null check (broker in ('fidelity', 'robinhood')),
    broker_tx_id text,
    tx_date date not null,
    settle_date date,
    symbol text,
    tx_type text not null check (
        tx_type in (
            'buy', 'sell', 'dividend', 'interest', 'deposit', 'withdrawal',
            'internal_transfer_in', 'internal_transfer_out', 'fee', 'tax', 'split', 'other'
        )
    ),
    quantity numeric(20, 8),
    price numeric(20, 6),
    fees numeric(20, 4) not null default 0,
    net_amount numeric(20, 4) not null,
    currency text not null default 'USD',
    description text not null default '',
    is_internal_transfer boolean not null default false,
    transfer_pair_fingerprint text,
    source text not null,
    created_at timestamptz not null default now()
);

create index if not exists transactions_account_id_idx on public.transactions (account_id);
create index if not exists transactions_symbol_idx on public.transactions (symbol);
create index if not exists transactions_tx_date_idx on public.transactions (tx_date desc);
create index if not exists transactions_fingerprint_idx on public.transactions (fingerprint);

-- 6. cash_balances
create table if not exists public.cash_balances (
    id bigint generated always as identity primary key,
    snapshot_id bigint not null references public.portfolio_snapshots(id) on delete cascade,
    account_id text not null references public.accounts(account_id) on delete restrict,
    broker text not null check (broker in ('fidelity', 'robinhood')),
    bucket text not null check (
        bucket in ('emergency_cash', 'tax_reserve', 'investable_cash', 'unclassified_cash')
    ),
    symbol text not null default 'CASH',
    amount numeric(20, 4) not null,
    currency text not null default 'USD',
    as_of timestamptz not null,
    source text not null,
    created_at timestamptz not null default now()
);

create index if not exists cash_balances_snapshot_id_idx on public.cash_balances (snapshot_id);
create index if not exists cash_balances_account_id_idx on public.cash_balances (account_id);

-- 7. market_prices
create table if not exists public.market_prices (
    id bigint generated always as identity primary key,
    symbol text not null,
    price_date date not null,
    close_price numeric(20, 6) not null,
    currency text not null default 'USD',
    source text not null,
    fetched_at timestamptz not null default now(),
    unique (symbol, price_date, source)
);

create index if not exists market_prices_symbol_date_idx on public.market_prices (symbol, price_date desc);

-- 8. investment_theses
create table if not exists public.investment_theses (
    id bigint generated always as identity primary key,
    symbol text not null,
    status text not null check (status in ('active', 'watch', 'invalidated', 'exited')),
    thesis_summary text not null,
    moat_width text check (moat_width in ('wide', 'narrow', 'none')),
    earnings_quality_grade text check (earnings_quality_grade in ('A', 'B', 'C', 'D', 'F')),
    capital_allocation_grade text check (capital_allocation_grade in ('A', 'B', 'C', 'D', 'F')),
    kill_criteria jsonb not null default '[]'::jsonb,
    as_of timestamptz not null default now(),
    created_at timestamptz not null default now()
);

create index if not exists investment_theses_symbol_idx on public.investment_theses (symbol);

-- 9. valuation_snapshots
create table if not exists public.valuation_snapshots (
    id bigint generated always as identity primary key,
    symbol text not null,
    thesis_id bigint references public.investment_theses(id) on delete set null,
    bear_value numeric(20, 4) not null,
    base_value numeric(20, 4) not null,
    bull_value numeric(20, 4) not null,
    current_price numeric(20, 4) not null,
    margin_of_safety_pct numeric(10, 4),
    methods_used jsonb not null default '{}'::jsonb,
    assumptions jsonb not null default '{}'::jsonb,
    as_of timestamptz not null default now(),
    created_at timestamptz not null default now()
);

create index if not exists valuation_snapshots_thesis_id_idx on public.valuation_snapshots (thesis_id);
create index if not exists valuation_snapshots_symbol_as_of_idx on public.valuation_snapshots (symbol, as_of desc);

-- 10. recommendations
create table if not exists public.recommendations (
    id bigint generated always as identity primary key,
    snapshot_id bigint not null references public.portfolio_snapshots(id) on delete cascade,
    valuation_snapshot_id bigint references public.valuation_snapshots(id) on delete set null,
    symbol text not null,
    action text not null check (action in ('Strong Buy', 'Accumulate', 'Hold', 'Trim', 'Exit / Review')),
    resolution_priority text not null check (resolution_priority in ('P0', 'P1', 'P2', 'P3', 'P4')),
    conflict_note text not null default '',
    rationale text not null,
    risks text not null default '',
    confidence text not null check (confidence in ('high', 'medium', 'low')),
    re_eval_trigger text not null default '',
    as_of timestamptz not null default now(),
    created_at timestamptz not null default now()
);

create index if not exists recommendations_snapshot_id_idx on public.recommendations (snapshot_id);
create index if not exists recommendations_valuation_snapshot_id_idx on public.recommendations (valuation_snapshot_id);
create index if not exists recommendations_symbol_idx on public.recommendations (symbol);

-- 11. decision_logs
create table if not exists public.decision_logs (
    id bigint generated always as identity primary key,
    recommendation_id bigint references public.recommendations(id) on delete set null,
    symbol text not null,
    decision_state text not null check (
        decision_state in ('executed_and_recorded', 'deferred_with_reminder', 'rejected_with_reason')
    ),
    executed_price numeric(20, 6),
    executed_quantity numeric(20, 8),
    executed_at timestamptz,
    reminder_condition text,
    rejection_reason text,
    pre_trade_challenge_notes text not null default '',
    created_at timestamptz not null default now()
);

create index if not exists decision_logs_recommendation_id_idx on public.decision_logs (recommendation_id);
create index if not exists decision_logs_symbol_idx on public.decision_logs (symbol);

-- 12. data_quality_logs
create table if not exists public.data_quality_logs (
    id bigint generated always as identity primary key,
    snapshot_id bigint references public.portfolio_snapshots(id) on delete cascade,
    code text not null,
    severity text not null check (severity in ('critical', 'warning', 'info')),
    message text not null,
    account_id text,
    symbol text,
    blocks_recommendations boolean not null default false,
    details jsonb not null default '{}'::jsonb,
    checked_at timestamptz not null default now()
);

create index if not exists data_quality_logs_snapshot_id_idx on public.data_quality_logs (snapshot_id);
create index if not exists data_quality_logs_severity_idx on public.data_quality_logs (severity);
create index if not exists data_quality_logs_checked_at_idx on public.data_quality_logs (checked_at desc);

-- Security: Enable Row Level Security on ALL public tables (default-deny for anon/authenticated Data API).
-- Backend Python workers connect via privileged service_role / direct DB credentials.
-- Phase 3 (Web UI) will add scoped authenticated owner policies before exposing tables via Data API.
alter table public.accounts enable row level security;
alter table public.portfolio_snapshots enable row level security;
alter table public.positions enable row level security;
alter table public.tax_lots enable row level security;
alter table public.transactions enable row level security;
alter table public.cash_balances enable row level security;
alter table public.market_prices enable row level security;
alter table public.investment_theses enable row level security;
alter table public.valuation_snapshots enable row level security;
alter table public.recommendations enable row level security;
alter table public.decision_logs enable row level security;
alter table public.data_quality_logs enable row level security;
