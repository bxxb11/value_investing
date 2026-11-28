-- Tighten V1.0 backend-only security: revoke Data API / GraphQL schema exposure
-- from anon and authenticated roles on our 12 portfolio tables (service_role retains access).
revoke all on table
    public.accounts,
    public.portfolio_snapshots,
    public.positions,
    public.tax_lots,
    public.transactions,
    public.cash_balances,
    public.market_prices,
    public.investment_theses,
    public.valuation_snapshots,
    public.recommendations,
    public.decision_logs,
    public.data_quality_logs
from anon, authenticated;
