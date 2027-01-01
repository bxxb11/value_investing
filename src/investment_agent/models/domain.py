"""Canonical domain entities using exact Decimal arithmetic (no float)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Broker(StrEnum):
    """Supported V1 brokers."""

    FIDELITY = "fidelity"
    ROBINHOOD = "robinhood"
    SCHWAB = "schwab"


class AccountType(StrEnum):
    """Account tax classifications."""

    TAXABLE = "taxable"
    TRADITIONAL_IRA = "traditional_ira"
    ROTH_IRA = "roth_ira"
    ROLLOVER_IRA = "rollover_ira"
    UNKNOWN = "unknown"


class AssetType(StrEnum):
    """Canonical asset categories."""

    EQUITY = "equity"
    ETF = "etf"
    MUTUAL_FUND = "mutual_fund"
    CASH = "cash"
    OPTION = "option"
    OTHER = "other"


class TransactionType(StrEnum):
    """Normalized transaction classifications."""

    BUY = "buy"
    SELL = "sell"
    DIVIDEND = "dividend"
    INTEREST = "interest"
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    INTERNAL_TRANSFER_IN = "internal_transfer_in"
    INTERNAL_TRANSFER_OUT = "internal_transfer_out"
    FEE = "fee"
    TAX = "tax"
    SPLIT = "split"
    OTHER = "other"


class CashBucket(StrEnum):
    """Explicit cash separation per PRD §1.3."""

    EMERGENCY_CASH = "emergency_cash"
    TAX_RESERVE = "tax_reserve"
    INVESTABLE_CASH = "investable_cash"
    UNCLASSIFIED_CASH = "unclassified_cash"


class DataQualitySeverity(StrEnum):
    """Severity levels for Data Quality findings."""

    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


class DataQualityStatus(StrEnum):
    """Aggregate P0 Data Quality Gate state."""

    PASSED = "passed"
    WARNING = "warning"
    BLOCKED = "blocked"


class Account(BaseModel):
    """Brokerage account record preserving source broker and tax classification."""

    account_id: str
    broker: Broker
    account_name: str = ""
    account_type: AccountType = AccountType.UNKNOWN
    currency: str = "USD"
    is_active: bool = True


class Position(BaseModel):
    """Unified position schema aligned with PRD v1.2 §5.1."""

    account_id: str
    broker: Broker
    account_type: AccountType = AccountType.UNKNOWN
    symbol: str
    asset_type: AssetType = AssetType.EQUITY
    quantity: Decimal | None
    average_cost: Decimal | None = None
    market_price: Decimal | None = None
    market_value: Decimal
    unrealized_pnl: Decimal | None = None
    currency: str = "USD"
    as_of: datetime
    source: str


class TaxLot(BaseModel):
    """Per-account cost-basis lot record (never collapsed into average_cost)."""

    account_id: str
    broker: Broker
    symbol: str
    lot_id: str
    acquired_date: date
    original_quantity: Decimal
    remaining_quantity: Decimal
    cost_basis_per_share: Decimal
    total_cost_basis: Decimal
    currency: str = "USD"
    source: str
    as_of: datetime


class Transaction(BaseModel):
    """Normalized ledger transaction with deterministic SHA-256 fingerprint."""

    fingerprint: str
    account_id: str
    broker: Broker
    broker_tx_id: str | None = None
    tx_date: date
    settle_date: date | None = None
    symbol: str | None = None
    tx_type: TransactionType
    quantity: Decimal | None = None
    price: Decimal | None = None
    fees: Decimal = Decimal("0")
    net_amount: Decimal
    currency: str = "USD"
    description: str = ""
    is_internal_transfer: bool = False
    transfer_pair_fingerprint: str | None = None
    source: str


class CashBalance(BaseModel):
    """Account-level cash or money-market core sweep balance."""

    account_id: str
    broker: Broker
    bucket: CashBucket = CashBucket.UNCLASSIFIED_CASH
    symbol: str = "CASH"
    amount: Decimal
    currency: str = "USD"
    as_of: datetime
    source: str


class MarketPrice(BaseModel):
    """Closing market price observation used for staleness and valuation checks."""

    symbol: str
    price_date: date
    close_price: Decimal
    currency: str = "USD"
    source: str = "yfinance"


class AccountBreakdown(BaseModel):
    """Per-account slice inside a cross-broker AggregatedPosition."""

    account_id: str
    broker: Broker
    account_type: AccountType
    quantity: Decimal
    average_cost: Decimal | None
    market_value: Decimal
    unrealized_pnl: Decimal | None


class AggregatedPosition(BaseModel):
    """Cross-account aggregated holding for a single symbol."""

    symbol: str
    asset_type: AssetType
    total_quantity: Decimal
    weighted_average_cost: Decimal | None
    market_price: Decimal | None
    total_market_value: Decimal
    total_unrealized_pnl: Decimal | None
    weight_pct: Decimal
    account_breakdown: list[AccountBreakdown] = Field(default_factory=list)


class DataQualityIssue(BaseModel):
    """Individual P0 data quality finding."""

    code: str
    severity: DataQualitySeverity
    message: str
    account_id: str | None = None
    symbol: str | None = None
    blocks_recommendations: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class DataQualityReport(BaseModel):
    """Result of running the P0 Data Quality Gate."""

    passed: bool
    status: DataQualityStatus
    issues: list[DataQualityIssue] = Field(default_factory=list)
    checked_at: datetime

    @property
    def critical_issues(self) -> list[DataQualityIssue]:
        """Return only critical blocking issues."""
        return [issue for issue in self.issues if issue.severity == DataQualitySeverity.CRITICAL]

    def summary(self) -> str:
        """Return a concise human-readable summary."""
        return (
            f"status={self.status.value}, passed={self.passed}, "
            f"critical={len(self.critical_issues)}, total_issues={len(self.issues)}"
        )


class ReconciliationResult(BaseModel):
    """Totals and discrepancy findings from portfolio reconciliation."""

    passed: bool
    invested_value: Decimal
    total_cash: Decimal
    net_liquidation_value: Decimal
    issues: list[DataQualityIssue] = Field(default_factory=list)


class PortfolioSnapshot(BaseModel):
    """Point-in-time reconciled snapshot combining positions, cash, and DQ state."""

    as_of: datetime
    accounts: list[Account]
    positions: list[Position]
    aggregated_positions: list[AggregatedPosition]
    cash_balances: list[CashBalance]
    tax_lots: list[TaxLot] = Field(default_factory=list)
    net_liquidation_value: Decimal
    invested_value: Decimal
    total_cash: Decimal
    net_external_contributions: Decimal = Decimal("0")
    broker_basis_dates: dict[str, str] = Field(default_factory=dict)
    reconciliation: ReconciliationResult
    dq_report: DataQualityReport
