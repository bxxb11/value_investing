"""CSV normalization, transaction deduplication, and transfer detection."""

from investment_agent.ingestion.base import (
    build_transaction_fingerprint,
    normalize_symbol,
    parse_date,
    parse_decimal,
)
from investment_agent.ingestion.deduplicator import DeduplicationResult, deduplicate_transactions
from investment_agent.ingestion.fidelity import (
    parse_fidelity_positions_csv,
    parse_fidelity_transactions_csv,
)
from investment_agent.ingestion.robinhood import (
    parse_robinhood_positions_csv,
    parse_robinhood_transactions_csv,
)
from investment_agent.ingestion.transfers import (
    TransferDetectionResult,
    compute_net_external_contributions,
    detect_internal_transfers,
)

__all__ = [
    "DeduplicationResult",
    "TransferDetectionResult",
    "build_transaction_fingerprint",
    "compute_net_external_contributions",
    "deduplicate_transactions",
    "detect_internal_transfers",
    "normalize_symbol",
    "parse_date",
    "parse_decimal",
    "parse_fidelity_positions_csv",
    "parse_fidelity_transactions_csv",
    "parse_robinhood_positions_csv",
    "parse_robinhood_transactions_csv",
]
