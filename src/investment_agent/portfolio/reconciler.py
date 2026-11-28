"""Deterministic reconciliation checks across positions, cash balances, and tax lots."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from investment_agent.models.domain import (
    CashBalance,
    DataQualityIssue,
    DataQualitySeverity,
    Position,
    ReconciliationResult,
    TaxLot,
)


def reconcile_portfolio(
    positions: list[Position],
    cash_balances: list[CashBalance],
    *,
    expected_cash_by_account: dict[str, Decimal] | None = None,
    expected_total_by_account: dict[str, Decimal] | None = None,
    tax_lots: list[TaxLot] | None = None,
) -> ReconciliationResult:
    """Reconcile position market values, per-account cash, account totals, and tax lots."""
    issues: list[DataQualityIssue] = []

    invested_value = Decimal("0")
    account_invested: dict[str, Decimal] = defaultdict(Decimal)
    account_symbol_qty: dict[tuple[str, str], Decimal] = defaultdict(Decimal)

    for pos in positions:
        invested_value += pos.market_value
        account_invested[pos.account_id] += pos.market_value
        if pos.quantity is not None:
            account_symbol_qty[(pos.account_id, pos.symbol)] += pos.quantity

        if pos.quantity is not None and pos.market_price is not None:
            expected_mv = (pos.quantity * pos.market_price).quantize(Decimal("0.0001"))
            tolerance = max(Decimal("0.05"), abs(pos.market_value) * Decimal("0.001"))
            diff = abs(expected_mv - pos.market_value)
            if diff > tolerance:
                issues.append(
                    DataQualityIssue(
                        code="POSITION_VALUE_MISMATCH",
                        severity=DataQualitySeverity.CRITICAL,
                        message=(
                            f"Position {pos.symbol} in {pos.account_id} has market_value="
                            f"{pos.market_value}, expected qty*price={expected_mv} (diff={diff})."
                        ),
                        account_id=pos.account_id,
                        symbol=pos.symbol,
                        blocks_recommendations=True,
                        details={
                            "market_value": str(pos.market_value),
                            "expected_market_value": str(expected_mv),
                            "difference": str(diff),
                        },
                    )
                )

    total_cash = Decimal("0")
    account_cash: dict[str, Decimal] = defaultdict(Decimal)
    for cash in cash_balances:
        total_cash += cash.amount
        account_cash[cash.account_id] += cash.amount

    if expected_cash_by_account:
        for acct_id, expected_cash in expected_cash_by_account.items():
            actual_cash = account_cash.get(acct_id, Decimal("0"))
            diff = abs(actual_cash - expected_cash)
            if diff > Decimal("0.01"):
                issues.append(
                    DataQualityIssue(
                        code="CASH_MISMATCH",
                        severity=DataQualitySeverity.CRITICAL,
                        message=(
                            f"Cash mismatch in {acct_id}: parsed={actual_cash}, "
                            f"expected={expected_cash} (diff={diff})."
                        ),
                        account_id=acct_id,
                        blocks_recommendations=True,
                        details={
                            "actual_cash": str(actual_cash),
                            "expected_cash": str(expected_cash),
                            "difference": str(diff),
                        },
                    )
                )

    if expected_total_by_account:
        for acct_id, expected_total in expected_total_by_account.items():
            actual_total = account_invested.get(acct_id, Decimal("0")) + account_cash.get(
                acct_id, Decimal("0")
            )
            diff = abs(actual_total - expected_total)
            if diff > Decimal("0.05"):
                issues.append(
                    DataQualityIssue(
                        code="ACCOUNT_TOTAL_MISMATCH",
                        severity=DataQualitySeverity.CRITICAL,
                        message=(
                            f"Account total mismatch in {acct_id}: parsed={actual_total}, "
                            f"expected={expected_total} (diff={diff})."
                        ),
                        account_id=acct_id,
                        blocks_recommendations=True,
                        details={
                            "actual_total": str(actual_total),
                            "expected_total": str(expected_total),
                            "difference": str(diff),
                        },
                    )
                )

    if tax_lots:
        lot_qty_by_key: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for lot in tax_lots:
            lot_qty_by_key[(lot.account_id, lot.symbol)] += lot.remaining_quantity

        for key, lot_qty in lot_qty_by_key.items():
            pos_qty = account_symbol_qty.get(key)
            if pos_qty is None or abs(lot_qty - pos_qty) > Decimal("0.0001"):
                issues.append(
                    DataQualityIssue(
                        code="TAX_LOT_MISMATCH",
                        severity=DataQualitySeverity.CRITICAL,
                        message=(
                            f"Tax lot quantity {lot_qty} does not match position quantity "
                            f"{pos_qty} for {key[1]} in {key[0]}."
                        ),
                        account_id=key[0],
                        symbol=key[1],
                        blocks_recommendations=True,
                        details={
                            "tax_lot_quantity": str(lot_qty),
                            "position_quantity": str(pos_qty),
                        },
                    )
                )

    net_liq = (invested_value + total_cash).quantize(Decimal("0.0001"))
    passed = not any(issue.severity == DataQualitySeverity.CRITICAL for issue in issues)
    return ReconciliationResult(
        passed=passed,
        invested_value=invested_value.quantize(Decimal("0.0001")),
        total_cash=total_cash.quantize(Decimal("0.0001")),
        net_liquidation_value=net_liq,
        issues=issues,
    )
