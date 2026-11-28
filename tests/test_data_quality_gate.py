"""Tests for P0 Data Quality Gate blocking rules and trading-day staleness."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from investment_agent.models.domain import (
    Broker,
    DataQualityStatus,
    MarketPrice,
    Position,
)
from investment_agent.portfolio.reconciler import reconcile_portfolio
from investment_agent.quality.gate import (
    DataQualityBlockedError,
    assert_recommendations_allowed,
    run_data_quality_gate,
    trading_days_between,
)


def _sample_position(
    *,
    quantity: Decimal | None = Decimal("10"),
    average_cost: Decimal | None = Decimal("100"),
    market_price: Decimal | None = Decimal("110"),
    market_value: Decimal = Decimal("1100"),
) -> Position:
    return Position(
        account_id="fidelity_Z1",
        broker=Broker.FIDELITY,
        symbol="AAPL",
        quantity=quantity,
        average_cost=average_cost,
        market_price=market_price,
        market_value=market_value,
        as_of=datetime(2026, 11, 27, 16, 0, tzinfo=UTC),
        source="test",
    )


def test_trading_days_between_skips_weekends_and_holidays() -> None:
    # Friday Nov 20, 2026 -> Monday Nov 23, 2026 = 1 trading day
    assert trading_days_between(date(2026, 11, 20), date(2026, 11, 23)) == 1
    # Wednesday Nov 25, 2026 -> Friday Nov 27, 2026 (Nov 26 is Thanksgiving) = 1 trading day
    assert trading_days_between(date(2026, 11, 25), date(2026, 11, 27)) == 1
    # Thursday Nov 19, 2026 -> Monday Nov 23, 2026 = 2 trading days
    assert trading_days_between(date(2026, 11, 19), date(2026, 11, 23)) == 2


def test_dq_gate_passes_on_fresh_prices_and_valid_positions() -> None:
    pos = [_sample_position()]
    rec = reconcile_portfolio(pos, [])
    report = run_data_quality_gate(
        positions=pos,
        cash_balances=[],
        reconciliation=rec,
        market_prices=[
            MarketPrice(symbol="AAPL", price_date=date(2026, 11, 20), close_price=Decimal("110"))
        ],
        reference_date=date(2026, 11, 23),  # Friday close checked on Monday = 1 trading day
    )
    assert report.passed is True
    assert report.status == DataQualityStatus.PASSED
    assert_recommendations_allowed(report)


def test_dq_gate_blocks_stale_price_missing_cost_basis_and_empty_portfolio() -> None:
    # 1. Stale price (> 1 trading day)
    pos = [_sample_position()]
    rec = reconcile_portfolio(pos, [])
    stale_report = run_data_quality_gate(
        positions=pos,
        cash_balances=[],
        reconciliation=rec,
        market_prices=[
            MarketPrice(symbol="AAPL", price_date=date(2026, 11, 19), close_price=Decimal("110"))
        ],
        reference_date=date(2026, 11, 23),
    )
    assert stale_report.passed is False
    assert stale_report.status == DataQualityStatus.BLOCKED
    assert {i.code for i in stale_report.critical_issues} == {"PRICE_STALE"}
    with pytest.raises(DataQualityBlockedError):
        assert_recommendations_allowed(stale_report)

    # 2. Missing cost basis & quantity
    bad_pos = [_sample_position(quantity=None, average_cost=None, market_value=Decimal("0"))]
    bad_rec = reconcile_portfolio(bad_pos, [])
    bad_report = run_data_quality_gate(positions=bad_pos, cash_balances=[], reconciliation=bad_rec)
    assert {i.code for i in bad_report.critical_issues} >= {
        "MISSING_QUANTITY",
        "MISSING_COST_BASIS",
    }

    # 3. Empty portfolio
    empty_rec = reconcile_portfolio([], [])
    empty_report = run_data_quality_gate(positions=[], cash_balances=[], reconciliation=empty_rec)
    assert empty_report.passed is False
    assert empty_report.critical_issues[0].code == "EMPTY_PORTFOLIO"
