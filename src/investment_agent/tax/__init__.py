"""Deterministic Robinhood YTD realized sales and tax-saving analytics."""

from investment_agent.tax.engine import analyze_robinhood_taxes
from investment_agent.tax.formatter import format_tax_report_markdown
from investment_agent.tax.models import (
    ApproachingLongTermLot,
    CostBasisStatus,
    FifoPositionDrift,
    HarvestCandidate,
    HoldingTerm,
    OptionRealizedRecord,
    PairedTaxPlan,
    RealizedSaleRecord,
    RobinhoodTaxReport,
    SymbolYtdTaxSummary,
    TaxActionPriority,
    TaxSavingAction,
)

__all__ = [
    "ApproachingLongTermLot",
    "CostBasisStatus",
    "FifoPositionDrift",
    "HarvestCandidate",
    "HoldingTerm",
    "OptionRealizedRecord",
    "PairedTaxPlan",
    "RealizedSaleRecord",
    "RobinhoodTaxReport",
    "SymbolYtdTaxSummary",
    "TaxActionPriority",
    "TaxSavingAction",
    "analyze_robinhood_taxes",
    "format_tax_report_markdown",
]
