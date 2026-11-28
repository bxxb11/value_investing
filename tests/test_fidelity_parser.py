"""Tests for Fidelity positions and transactions CSV parsers."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from investment_agent.ingestion.fidelity import (
    parse_fidelity_positions_csv,
    parse_fidelity_transactions_csv,
)
from investment_agent.models.domain import AssetType, Broker, TransactionType


def test_parse_fidelity_positions_sample() -> None:
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    accounts, positions, cash = parse_fidelity_positions_csv(
        Path("data/samples/fidelity_positions_sample.csv"),
        as_of=as_of,
    )

    assert len(accounts) == 1
    assert accounts[0].account_id == "fidelity_Z10000001"
    assert accounts[0].broker == Broker.FIDELITY

    # SPAXX** must route to CashBalance and Pending Activity must be skipped
    assert len(cash) == 1
    assert cash[0].symbol == "SPAXX"
    assert cash[0].amount == Decimal("25000.00")

    assert len(positions) == 2
    by_sym = {p.symbol: p for p in positions}
    assert by_sym["VOO"].asset_type == AssetType.ETF
    assert by_sym["VOO"].quantity == Decimal("200")
    assert by_sym["VOO"].average_cost == Decimal("440.00")
    assert by_sym["VOO"].market_value == Decimal("106000.00")
    assert by_sym["MSFT"].unrealized_pnl == Decimal("14000.00")


def test_parse_fidelity_transactions_sample() -> None:
    txs = parse_fidelity_transactions_csv(Path("data/samples/fidelity_transactions_sample.csv"))
    assert len(txs) == 4
    types = [tx.tx_type for tx in txs]
    assert types == [
        TransactionType.DEPOSIT,
        TransactionType.BUY,
        TransactionType.DIVIDEND,
        TransactionType.WITHDRAWAL,
    ]
    assert txs[1].symbol == "VOO"
    assert txs[1].net_amount == Decimal("-5250.00")
    assert txs[3].net_amount == Decimal("-10000.00")
