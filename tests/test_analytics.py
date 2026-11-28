"""Tests for XIRR, TWR, CAGR, drawdown, and IPS constraint checks."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from investment_agent.analytics.metrics import (
    compute_cagr,
    compute_drawdown_pct,
    compute_twr,
    compute_xirr,
    evaluate_ips_constraints,
)
from investment_agent.config.constitution import load_constitution
from investment_agent.ingestion.robinhood import parse_robinhood_positions_csv
from investment_agent.portfolio.snapshot import build_portfolio_snapshot


def test_xirr_twr_cagr_and_drawdown() -> None:
    # Invest $10,000 on Jan 1, worth $11,000 one year later -> ~10% XIRR
    xirr = compute_xirr(
        [
            (date(2025, 1, 1), Decimal("-10000")),
            (date(2026, 1, 1), Decimal("11000")),
        ]
    )
    assert xirr is not None
    assert abs(xirr - Decimal("0.10")) < Decimal("0.001")

    twr = compute_twr([Decimal("0.10"), Decimal("-0.05")])
    assert twr == Decimal("0.045000")

    cagr = compute_cagr(Decimal("10000"), Decimal("12100"), Decimal("2"))
    assert cagr is not None
    assert abs(cagr - Decimal("0.10")) < Decimal("0.0001")

    assert compute_drawdown_pct(Decimal("120000"), Decimal("108000")) == Decimal("10.00")


def test_ips_single_stock_cap_and_etf_exemption() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    accts, pos, cash = parse_robinhood_positions_csv(
        Path("data/samples/robinhood_110k_sample.csv"),
        as_of=as_of,
    )
    snap = build_portfolio_snapshot(
        accounts=accts,
        positions=pos,
        cash_balances=cash,
        as_of=as_of,
    )

    # In robinhood_110k_sample.csv: VOO is 57.82% (ETF -> exempt from 15% single-stock cap),
    # MSFT is 19.09% (> 15% single-stock cap!), BRK.B is 14.64% (<= 15%), Cash is 8.45% (>= 5%).
    check = evaluate_ips_constraints(
        snap,
        constitution,
        sector_by_symbol={"VOO": "Broad Index / ETF", "MSFT": "Technology", "BRK.B": "Financials"},
        peak_nlv=Decimal("125000"),
    )
    assert check.passed is False
    assert "MSFT" in check.breached_single_stocks
    assert "VOO" not in check.breached_single_stocks
    assert check.breached_sectors == {}
    assert check.cash_floor_breached is False
    assert check.drawdown_review_triggered is True
