"""Layer 1 Deterministic Research Harness: PIT valuation percentiles and SEC slicing."""

from investment_agent.research.filing_slicer import (
    FilingSectionSlice,
    FilingSliceResult,
    SecFilingSlicer,
    slice_filing_html,
)
from investment_agent.research.models import (
    AbsoluteSanityMetrics,
    CapitalEfficiencyMetrics,
    GuidanceAndEstimateMetrics,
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
    "MetricPercentileResult",
    "PITQuarterlyPoint",
    "ResearchPack",
    "SecFilingSlicer",
    "ShareholderReturnMetrics",
    "build_research_pack_from_payloads",
    "fetch_and_build_research_pack",
    "format_research_pack_markdown",
    "slice_filing_html",
]
