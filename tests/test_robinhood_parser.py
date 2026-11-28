"""Tests for Robinhood positions and transactions CSV parsers."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from investment_agent.ingestion.robinhood import (
    parse_robinhood_positions_csv,
    parse_robinhood_transactions_csv,
)
from investment_agent.models.domain import Broker, TransactionType


def test_parse_robinhood_positions_sample() -> None:
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    accounts, positions, cash = parse_robinhood_positions_csv(
        Path("data/samples/robinhood_positions_sample.csv"),
        as_of=as_of,
    )

    assert len(accounts) == 1
    assert accounts[0].account_id == "robinhood_RH-9001"
    assert accounts[0].broker == Broker.ROBINHOOD
    assert len(cash) == 1
    assert cash[0].amount == Decimal("9000")
    assert len(positions) == 2
    by_sym = {p.symbol: p for p in positions}
    assert by_sym["BRK.B"].quantity == Decimal("50")
    assert by_sym["VOO"].market_value == Decimal("53000.00")


def test_parse_robinhood_transactions_multiline_and_parentheses() -> None:
    txs = parse_robinhood_transactions_csv(Path("data/samples/robinhood_transactions_sample.csv"))
    assert len(txs) == 3
    assert txs[0].tx_type == TransactionType.BUY
    assert txs[0].symbol == "BRK.B"
    assert txs[0].net_amount == Decimal("-4550.00")
    assert "Class B Market Buy" in txs[0].description

    assert txs[1].tx_type == TransactionType.DIVIDEND
    assert txs[1].symbol == "VOO"
    assert txs[2].tx_type == TransactionType.DEPOSIT
    assert txs[2].net_amount == Decimal("10000.00")
