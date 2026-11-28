"""Cross-account internal transfer detection and external contribution accounting."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field

from investment_agent.models.domain import Transaction, TransactionType


class TransferDetectionResult(BaseModel):
    """Result of matching cross-account internal cash transfers."""

    transactions: list[Transaction]
    matched_pairs: list[tuple[str, str]] = Field(default_factory=list)


def detect_internal_transfers(
    transactions: list[Transaction],
    *,
    max_days_apart: int = 5,
    amount_tolerance: Decimal = Decimal("0.01"),
) -> TransferDetectionResult:
    """Pair matching withdrawal/deposit rows across distinct accounts as internal transfers.

    Internal transfers (e.g., Fidelity -> Robinhood) must never be counted as new external
    capital contributions per PRD §1.2 and §5.1.
    """
    updated = [tx.model_copy(deep=True) for tx in transactions]
    withdrawals: list[int] = [
        idx
        for idx, tx in enumerate(updated)
        if tx.tx_type == TransactionType.WITHDRAWAL and not tx.is_internal_transfer
    ]
    deposits: list[int] = [
        idx
        for idx, tx in enumerate(updated)
        if tx.tx_type == TransactionType.DEPOSIT and not tx.is_internal_transfer
    ]

    used_deposits: set[int] = set()
    matched_pairs: list[tuple[str, str]] = []

    for w_idx in sorted(withdrawals, key=lambda i: updated[i].tx_date):
        w_tx = updated[w_idx]
        w_abs = abs(w_tx.net_amount)
        best_dep_idx: int | None = None
        best_score: tuple[int, int] | None = None

        for d_idx in deposits:
            if d_idx in used_deposits:
                continue
            d_tx = updated[d_idx]
            if d_tx.account_id == w_tx.account_id:
                continue
            if abs(abs(d_tx.net_amount) - w_abs) > amount_tolerance:
                continue

            day_delta = (d_tx.tx_date - w_tx.tx_date).days
            if abs(day_delta) > max_days_apart:
                continue

            # Prefer deposits landing on or after withdrawal date, then closest date
            order_penalty = 0 if day_delta >= 0 else 1
            score = (order_penalty, abs(day_delta))
            if best_score is None or score < best_score:
                best_score = score
                best_dep_idx = d_idx

        if best_dep_idx is not None:
            used_deposits.add(best_dep_idx)
            d_tx = updated[best_dep_idx]

            w_tx.is_internal_transfer = True
            w_tx.tx_type = TransactionType.INTERNAL_TRANSFER_OUT
            w_tx.transfer_pair_fingerprint = d_tx.fingerprint

            d_tx.is_internal_transfer = True
            d_tx.tx_type = TransactionType.INTERNAL_TRANSFER_IN
            d_tx.transfer_pair_fingerprint = w_tx.fingerprint

            matched_pairs.append((w_tx.fingerprint, d_tx.fingerprint))

    return TransferDetectionResult(transactions=updated, matched_pairs=matched_pairs)


def compute_net_external_contributions(transactions: list[Transaction]) -> Decimal:
    """Compute net external cash contributions excluding matched internal transfers."""
    total = Decimal("0")
    for tx in transactions:
        if tx.is_internal_transfer or tx.tx_type in {
            TransactionType.INTERNAL_TRANSFER_IN,
            TransactionType.INTERNAL_TRANSFER_OUT,
        }:
            continue
        if tx.tx_type == TransactionType.DEPOSIT:
            total += abs(tx.net_amount)
        elif tx.tx_type == TransactionType.WITHDRAWAL:
            total -= abs(tx.net_amount)
    return total.quantize(Decimal("0.01"))
