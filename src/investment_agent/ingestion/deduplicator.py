"""Transaction deduplication and broker_tx_id conflict detection."""

from __future__ import annotations

from pydantic import BaseModel, Field

from investment_agent.models.domain import (
    DataQualityIssue,
    DataQualitySeverity,
    Transaction,
)


class DeduplicationResult(BaseModel):
    """Output of deduplicating incoming transactions against existing ledger rows."""

    unique_transactions: list[Transaction] = Field(default_factory=list)
    duplicate_fingerprints: list[str] = Field(default_factory=list)
    dq_issues: list[DataQualityIssue] = Field(default_factory=list)


def deduplicate_transactions(
    incoming: list[Transaction],
    existing: list[Transaction] | None = None,
) -> DeduplicationResult:
    """Deduplicate transactions by fingerprint and flag broker_tx_id value conflicts."""
    seen_fingerprints: set[str] = set()
    by_broker_tx_id: dict[tuple[str, str, str], Transaction] = {}

    for tx in existing or []:
        seen_fingerprints.add(tx.fingerprint)
        if tx.broker_tx_id:
            by_broker_tx_id[(tx.broker.value, tx.account_id, tx.broker_tx_id)] = tx

    unique: list[Transaction] = []
    duplicate_fps: list[str] = []
    issues: list[DataQualityIssue] = []

    for tx in incoming:
        if tx.broker_tx_id:
            tx_key = (tx.broker.value, tx.account_id, tx.broker_tx_id)
            prior = by_broker_tx_id.get(tx_key)
            if prior is not None and (
                prior.net_amount != tx.net_amount or prior.quantity != tx.quantity
            ):
                issues.append(
                    DataQualityIssue(
                        code="DUPLICATE_TRANSACTION_CONFLICT",
                        severity=DataQualitySeverity.CRITICAL,
                        message=(
                            f"Conflicting transaction payload for broker_tx_id={tx.broker_tx_id} "
                            f"in account {tx.account_id}."
                        ),
                        account_id=tx.account_id,
                        symbol=tx.symbol,
                        blocks_recommendations=True,
                        details={
                            "broker_tx_id": tx.broker_tx_id,
                            "existing_amount": str(prior.net_amount),
                            "incoming_amount": str(tx.net_amount),
                        },
                    )
                )
                continue

        if tx.fingerprint in seen_fingerprints:
            duplicate_fps.append(tx.fingerprint)
            continue

        seen_fingerprints.add(tx.fingerprint)
        if tx.broker_tx_id:
            by_broker_tx_id[(tx.broker.value, tx.account_id, tx.broker_tx_id)] = tx
        unique.append(tx)

    return DeduplicationResult(
        unique_transactions=unique,
        duplicate_fingerprints=duplicate_fps,
        dq_issues=issues,
    )
