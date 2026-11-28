"""Tests for cross-broker aggregation and reconciliation."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from investment_agent.ingestion.fidelity import parse_fidelity_positions_csv
from investment_agent.ingestion.robinhood import parse_robinhood_positions_csv
from investment_agent.models.domain import Broker, TaxLot
from investment_agent.portfolio.aggregator import aggregate_positions
from investment_agent.portfolio.reconciler import reconcile_portfolio


def test_cross_broker_aggregation_preserves_per_account_positions() -> None:
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    _, fid_pos, fid_cash = parse_fidelity_positions_csv(
        Path("data/samples/fidelity_positions_sample.csv"),
        as_of=as_of,
    )
    _, rh_pos, rh_cash = parse_robinhood_positions_csv(
        Path("data/samples/robinhood_positions_sample.csv"),
        as_of=as_of,
    )

    all_pos = fid_pos + rh_pos
    all_cash = fid_cash + rh_cash
    rec = reconcile_portfolio(all_pos, all_cash)

    assert rec.passed is True
    assert rec.invested_value == Decimal("266000.0000")
    assert rec.total_cash == Decimal("34000.0000")
    assert rec.net_liquidation_value == Decimal("300000.0000")

    agg = aggregate_positions(all_pos, rec.net_liquidation_value)
    by_sym = {item.symbol: item for item in agg}

    # VOO is held in both Fidelity (200 @ 440) and Robinhood (100 @ 470)
    voo = by_sym["VOO"]
    assert voo.total_quantity == Decimal("300")
    assert voo.weighted_average_cost == Decimal("450.000000")
    assert voo.total_market_value == Decimal("159000.0000")
    assert voo.weight_pct == Decimal("53.00")
    assert len(voo.account_breakdown) == 2
    assert {b.broker for b in voo.account_breakdown} == {Broker.FIDELITY, Broker.ROBINHOOD}


def test_reconciler_detects_cash_and_tax_lot_mismatches() -> None:
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    _, rh_pos, rh_cash = parse_robinhood_positions_csv(
        Path("data/samples/robinhood_positions_sample.csv"),
        as_of=as_of,
    )
    bad_lots = [
        TaxLot(
            account_id="robinhood_RH-9001",
            broker=Broker.ROBINHOOD,
            symbol="VOO",
            lot_id="lot-1",
            acquired_date=date(2026, 1, 10),
            original_quantity=Decimal("80"),
            remaining_quantity=Decimal("80"),  # Position has 100
            cost_basis_per_share=Decimal("470"),
            total_cost_basis=Decimal("37600"),
            source="manual",
            as_of=as_of,
        )
    ]

    rec = reconcile_portfolio(
        rh_pos,
        rh_cash,
        expected_cash_by_account={"robinhood_RH-9001": Decimal("10000.00")},
        tax_lots=bad_lots,
    )
    assert rec.passed is False
    codes = {issue.code for issue in rec.issues}
    assert "CASH_MISMATCH" in codes
    assert "TAX_LOT_MISMATCH" in codes
