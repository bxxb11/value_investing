"""Tests for transaction deduplication and cross-broker internal transfer matching."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from investment_agent.ingestion.deduplicator import deduplicate_transactions
from investment_agent.ingestion.fidelity import parse_fidelity_transactions_csv
from investment_agent.ingestion.robinhood import parse_robinhood_transactions_csv
from investment_agent.ingestion.transfers import (
    compute_net_external_contributions,
    detect_internal_transfers,
)
from investment_agent.models.domain import Broker, Transaction, TransactionType


def test_reimport_yields_zero_new_transactions() -> None:
    fid_txs = parse_fidelity_transactions_csv(Path("data/samples/fidelity_transactions_sample.csv"))
    rh_txs = parse_robinhood_transactions_csv(
        Path("data/samples/robinhood_transactions_sample.csv")
    )
    combined = fid_txs + rh_txs

    first_pass = deduplicate_transactions(combined)
    assert len(first_pass.unique_transactions) == 7
    assert first_pass.dq_issues == []

    second_pass = deduplicate_transactions(combined, existing=first_pass.unique_transactions)
    assert len(second_pass.unique_transactions) == 0
    assert len(second_pass.duplicate_fingerprints) == 7
    assert second_pass.dq_issues == []


def test_identical_same_day_fills_in_one_csv_remain_distinct(tmp_path: Path) -> None:
    csv_file = tmp_path / "same_day_fills.csv"
    csv_file.write_text(
        "\n".join(
            [
                "Run Date,Account Number,Action,Symbol,Quantity,Price ($),Amount ($)",
                "11/24/2026,Z10000001,YOU BOUGHT VOO,VOO,2,$530.00,-$1060.00",
                "11/24/2026,Z10000001,YOU BOUGHT VOO,VOO,2,$530.00,-$1060.00",
            ]
        ),
        encoding="utf-8",
    )
    txs = parse_fidelity_transactions_csv(csv_file)
    assert len(txs) == 2
    assert txs[0].fingerprint != txs[1].fingerprint

    dedup = deduplicate_transactions(txs)
    assert len(dedup.unique_transactions) == 2


def test_broker_tx_id_conflict_flags_critical_dq_issue() -> None:
    existing = [
        Transaction(
            fingerprint="fp-1",
            account_id="fidelity_Z1",
            broker=Broker.FIDELITY,
            broker_tx_id="TX-999",
            tx_date=date(2026, 11, 20),
            symbol="VOO",
            tx_type=TransactionType.BUY,
            quantity=Decimal("10"),
            price=Decimal("500"),
            net_amount=Decimal("-5000.00"),
            source="csv:1.csv",
        )
    ]
    incoming = [
        Transaction(
            fingerprint="fp-2",
            account_id="fidelity_Z1",
            broker=Broker.FIDELITY,
            broker_tx_id="TX-999",
            tx_date=date(2026, 11, 20),
            symbol="VOO",
            tx_type=TransactionType.BUY,
            quantity=Decimal("10"),
            price=Decimal("510"),
            net_amount=Decimal("-5100.00"),
            source="csv:2.csv",
        )
    ]
    result = deduplicate_transactions(incoming, existing=existing)
    assert len(result.unique_transactions) == 0
    assert len(result.dq_issues) == 1
    assert result.dq_issues[0].code == "DUPLICATE_TRANSACTION_CONFLICT"
    assert result.dq_issues[0].blocks_recommendations is True


def test_internal_transfer_fidelity_to_robinhood_excluded_from_external_contributions() -> None:
    fid_txs = parse_fidelity_transactions_csv(Path("data/samples/fidelity_transactions_sample.csv"))
    rh_txs = parse_robinhood_transactions_csv(
        Path("data/samples/robinhood_transactions_sample.csv")
    )
    res = detect_internal_transfers(fid_txs + rh_txs)

    assert len(res.matched_pairs) == 1
    transfer_txs = [tx for tx in res.transactions if tx.is_internal_transfer]
    assert len(transfer_txs) == 2
    assert {tx.tx_type for tx in transfer_txs} == {
        TransactionType.INTERNAL_TRANSFER_OUT,
        TransactionType.INTERNAL_TRANSFER_IN,
    }

    # Only the $15,000 external Fidelity deposit should count toward net external contributions
    assert compute_net_external_contributions(res.transactions) == Decimal("15000.00")
