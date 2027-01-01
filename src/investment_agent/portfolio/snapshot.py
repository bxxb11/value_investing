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


def refresh_snapshot_with_market_prices(
    base_snapshot: PortfolioSnapshot,
    market_prices: list[MarketPrice],
    *,
    reference_date: date | None = None,
    as_of: datetime | None = None,
    non_decision_brokers: Iterable[str] | None = None,
) -> PortfolioSnapshot:
    """Re-price a persisted PortfolioSnapshot using fresh closing prices.

    Preserves ``base_snapshot.broker_basis_dates`` (PRD §5.2 holdings basis date visibility)
    and ``base_snapshot.net_external_contributions`` while running the full reconciliation and
    P0 Data Quality Gate against ``market_prices``.
    """
    price_by_symbol: dict[str, MarketPrice] = {}
    for mp in market_prices:
        sym = mp.symbol.upper()
        prev = price_by_symbol.get(sym)
        if prev is None or mp.price_date > prev.price_date:
            price_by_symbol[sym] = mp

    refreshed_positions: list[Position] = []
    for pos in base_snapshot.positions:
        fresh = price_by_symbol.get(pos.symbol.upper())
        if fresh is None:
            refreshed_positions.append(pos)
            continue
        new_price = fresh.close_price
        if pos.quantity is not None:
            new_mv = (pos.quantity * new_price).quantize(Decimal("0.0001"))
            new_pnl = (
                (new_mv - (pos.quantity * pos.average_cost)).quantize(Decimal("0.0001"))
                if pos.average_cost is not None
                else pos.unrealized_pnl
            )
        else:
            new_mv = pos.market_value
            new_pnl = pos.unrealized_pnl
        refreshed_positions.append(
            pos.model_copy(
                update={
                    "market_price": new_price,
                    "market_value": new_mv,
                    "unrealized_pnl": new_pnl,
                }
            )
        )

    excluded_ids = {
        acct.account_id
        for acct in base_snapshot.accounts
        if is_non_decision_account(acct, non_decision_brokers=non_decision_brokers)
    }
    ref_day = reference_date or (as_of or base_snapshot.as_of).date()
    effective_prices = list(market_prices)
    seen_price_syms = set(price_by_symbol.keys())
    for pos in refreshed_positions:
        sym = pos.symbol.upper()
        if (
            pos.account_id in excluded_ids
            and sym not in seen_price_syms
            and pos.market_price is not None
        ):
            effective_prices.append(
                MarketPrice(
                    symbol=pos.symbol,
                    price_date=ref_day,
                    close_price=pos.market_price,
                    source="broker_nav_carryforward",
                )
            )
            seen_price_syms.add(sym)

    refreshed = build_portfolio_snapshot(
        accounts=base_snapshot.accounts,
        positions=refreshed_positions,
        cash_balances=base_snapshot.cash_balances,
        tax_lots=base_snapshot.tax_lots,
        market_prices=effective_prices,
        as_of=as_of or base_snapshot.as_of,
        reference_date=reference_date,
    )
    return refreshed.model_copy(
        update={
            "net_external_contributions": base_snapshot.net_external_contributions,
            "broker_basis_dates": dict(base_snapshot.broker_basis_dates),
        }
    )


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


DEFAULT_NON_DECISION_BROKERS: frozenset[str] = frozenset({"schwab"})


def is_401k_account(account: Account) -> bool:
    """Return True if an account represents an employer 401(k) plan."""
    combined = f"{account.account_name} {account.account_id}".lower()
    return "401(k)" in combined or "401k" in combined


def is_non_decision_account(
    account: Account,
    *,
    non_decision_brokers: Iterable[str] | None = None,
) -> bool:
    """Return True if an account is overview-only (401(k) or excluded broker like Schwab)."""
    if is_401k_account(account):
        return True
    excluded = (
        {b.strip().lower() for b in non_decision_brokers if b.strip()}
        if non_decision_brokers is not None
        else DEFAULT_NON_DECISION_BROKERS
    )
    return account.broker.value.lower() in excluded


def _split_excluded_accounts_from_snapshot(
    snapshot: PortfolioSnapshot,
    excluded_ids: set[str],
    *,
    excluded_brokers: set[str] | None = None,
) -> tuple[PortfolioSnapshot, Decimal]:
    if not excluded_ids:
        return snapshot, Decimal("0")

    excluded_invested = sum(
        (p.market_value for p in snapshot.positions if p.account_id in excluded_ids),
        Decimal("0"),
    )
    excluded_cash = sum(
        (c.amount for c in snapshot.cash_balances if c.account_id in excluded_ids),
        Decimal("0"),
    )
    excluded_nlv = (excluded_invested + excluded_cash).quantize(Decimal("0.0001"))

    kept_accounts = [a for a in snapshot.accounts if a.account_id not in excluded_ids]
    kept_positions = [p for p in snapshot.positions if p.account_id not in excluded_ids]
    kept_cash = [c for c in snapshot.cash_balances if c.account_id not in excluded_ids]
    kept_syms = {p.symbol.upper() for p in kept_positions}
    excluded_only_syms = {
        p.symbol.upper() for p in snapshot.positions if p.account_id in excluded_ids
    } - kept_syms
    ref_date = snapshot.as_of.date()
    kept_prices = [
        MarketPrice(
            symbol=p.symbol,
            price_date=ref_date,
            close_price=p.market_price,
            source=p.source or "snapshot",
        )
        for p in kept_positions
        if p.market_price is not None
    ]
    filtered = build_portfolio_snapshot(
        accounts=kept_accounts,
        positions=kept_positions,
        cash_balances=kept_cash,
        transactions=[],
        market_prices=kept_prices,
        extra_dq_issues=[
            i
            for i in snapshot.dq_report.issues
            if i.account_id not in excluded_ids
            and (i.symbol is None or i.symbol.upper() not in excluded_only_syms)
        ],
        as_of=snapshot.as_of,
        reference_date=ref_date,
    )
    kept_basis_dates = {
        k: v
        for k, v in snapshot.broker_basis_dates.items()
        if not excluded_brokers or k.lower() not in excluded_brokers
    }
    filtered = filtered.model_copy(
        update={
            "broker_basis_dates": kept_basis_dates,
            "net_external_contributions": snapshot.net_external_contributions,
        }
    )
    return filtered, excluded_nlv


def split_401k_from_snapshot(
    snapshot: PortfolioSnapshot,
) -> tuple[PortfolioSnapshot, Decimal]:
    """Return (investable_snapshot_without_401k, k401_total_nlv).

    401(k) employer plans are kept in portfolio overview/account rollups, but excluded
    from ETF/equity strategy routing, rebalancing, and PDI decision calculations.
    """
    k401_ids = {acct.account_id for acct in snapshot.accounts if is_401k_account(acct)}
    return _split_excluded_accounts_from_snapshot(snapshot, k401_ids)


def split_non_decision_from_snapshot(
    snapshot: PortfolioSnapshot,
    *,
    non_decision_brokers: Iterable[str] | None = None,
) -> tuple[PortfolioSnapshot, Decimal]:
    """Return (decision_snapshot, non_decision_total_nlv).

    Excludes 401(k) employer plans and configured overview-only brokers (default: schwab)
    from strategy routing, rebalancing, PDI decisions, DQ blocking, and staleness checks.
    """
    excluded_brokers = (
        {b.strip().lower() for b in non_decision_brokers if b.strip()}
        if non_decision_brokers is not None
        else set(DEFAULT_NON_DECISION_BROKERS)
    )
    excluded_ids = {
        acct.account_id
        for acct in snapshot.accounts
        if is_non_decision_account(acct, non_decision_brokers=excluded_brokers)
    }
    return _split_excluded_accounts_from_snapshot(
        snapshot,
        excluded_ids,
        excluded_brokers=excluded_brokers,
    )

