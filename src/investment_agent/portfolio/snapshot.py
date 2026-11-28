"""Snapshot builder combining ingestion, transfers, reconciliation, and P0 DQ Gate."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from investment_agent.ingestion.transfers import compute_net_external_contributions
from investment_agent.models.domain import (
    Account,
    CashBalance,
    DataQualityIssue,
    MarketPrice,
    PortfolioSnapshot,
    Position,
    TaxLot,
    Transaction,
)
from investment_agent.portfolio.aggregator import aggregate_positions
from investment_agent.portfolio.reconciler import reconcile_portfolio
from investment_agent.quality.gate import run_data_quality_gate


def build_portfolio_snapshot(
    *,
    accounts: list[Account],
    positions: list[Position],
    cash_balances: list[CashBalance],
    transactions: list[Transaction] | None = None,
    tax_lots: list[TaxLot] | None = None,
    market_prices: list[MarketPrice] | None = None,
    extra_dq_issues: list[DataQualityIssue] | None = None,
    expected_cash_by_account: dict[str, Decimal] | None = None,
    expected_total_by_account: dict[str, Decimal] | None = None,
    as_of: datetime | None = None,
    reference_date: date | None = None,
) -> PortfolioSnapshot:
    """Build a reconciled PortfolioSnapshot and evaluate the P0 Data Quality Gate."""
    snapshot_ts = as_of or datetime.now(UTC)
    ref_date = reference_date or snapshot_ts.date()

    reconciliation = reconcile_portfolio(
        positions,
        cash_balances,
        expected_cash_by_account=expected_cash_by_account,
        expected_total_by_account=expected_total_by_account,
        tax_lots=tax_lots,
    )

    dq_report = run_data_quality_gate(
        positions=positions,
        cash_balances=cash_balances,
        reconciliation=reconciliation,
        market_prices=market_prices,
        extra_issues=extra_dq_issues,
        reference_date=ref_date,
        checked_at=snapshot_ts,
    )

    aggregated = aggregate_positions(positions, reconciliation.net_liquidation_value)
    net_external = compute_net_external_contributions(transactions or [])

    broker_basis_dates: dict[str, str] = {}
    for pos in positions:
        broker_basis_dates[pos.broker.value] = pos.as_of.date().isoformat()
    for cash in cash_balances:
        broker_basis_dates.setdefault(cash.broker.value, cash.as_of.date().isoformat())

    return PortfolioSnapshot(
        as_of=snapshot_ts,
        accounts=accounts,
        positions=positions,
        aggregated_positions=aggregated,
        cash_balances=cash_balances,
        tax_lots=tax_lots or [],
        net_liquidation_value=reconciliation.net_liquidation_value,
        invested_value=reconciliation.invested_value,
        total_cash=reconciliation.total_cash,
        net_external_contributions=net_external,
        broker_basis_dates=broker_basis_dates,
        reconciliation=reconciliation,
        dq_report=dq_report,
    )
