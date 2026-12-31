"""Deterministic Robinhood YTD realized sales and tax-saving analytics."""

from investment_agent.tax.engine import analyze_robinhood_taxes, evaluate_tax_switch
from investment_agent.tax.formatter import (
    format_tax_report_markdown,
    format_tax_switch_markdown,
)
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
    TaxSwitchAnalysis,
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
    "TaxSwitchAnalysis",
    "analyze_robinhood_taxes",
    "evaluate_tax_switch",
    "format_tax_report_markdown",
    "format_tax_switch_markdown",
]
