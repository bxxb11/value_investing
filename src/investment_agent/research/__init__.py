"""Layer 1 Deterministic Research Harness: PIT valuation percentiles and SEC slicing."""

from investment_agent.research.filing_slicer import (
    FilingSectionSlice,
    FilingSliceResult,
    SecFilingSlicer,
    slice_filing_html,
)
from investment_agent.research.industry_pulse import (
    build_industry_pulse,
    fetch_yfinance_industry_inputs,
    format_industry_pulse_markdown,
)
from investment_agent.research.models import (
    AbsoluteSanityMetrics,
    CapitalEfficiencyMetrics,
    GuidanceAndEstimateMetrics,
    IndustryEtfMomentum,
    IndustryPeerMetric,
    IndustryPulseReport,
    MetricPercentileResult,
    PITQuarterlyPoint,
    ResearchPack,
    ShareholderReturnMetrics,
)
from investment_agent.research.pit_engine import (
    build_research_pack_from_payloads,
    fetch_and_build_research_pack,
    format_research_pack_markdown,
)

__all__ = [
    "AbsoluteSanityMetrics",
    "CapitalEfficiencyMetrics",
    "FilingSectionSlice",
    "FilingSliceResult",
    "GuidanceAndEstimateMetrics",
    "IndustryEtfMomentum",
    "IndustryPeerMetric",
    "IndustryPulseReport",
    "MetricPercentileResult",
    "PITQuarterlyPoint",
    "ResearchPack",
    "SecFilingSlicer",
    "ShareholderReturnMetrics",
    "build_industry_pulse",
    "build_research_pack_from_payloads",
    "fetch_and_build_research_pack",
    "fetch_yfinance_industry_inputs",
    "format_industry_pulse_markdown",
    "format_research_pack_markdown",
    "slice_filing_html",
]
