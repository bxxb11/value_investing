"""Strict Pydantic models for Layer 1 Deterministic Research Harness."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class PITQuarterlyPoint(BaseModel):
    """Single point-in-time quarterly observation (strictly filed <= as_of)."""

    fiscal_end: date
    filed_date: date
    fiscal_quarter: str  # e.g. "2026-Q3"
    price_on_filed: Decimal | None = None
    diluted_shares: Decimal | None = None
    market_cap_on_filed: Decimal | None = None
    ttm_revenue: Decimal | None = None
    ttm_operating_income: Decimal | None = None
    ttm_net_income: Decimal | None = None
    ttm_ocf: Decimal | None = None
    ttm_capex: Decimal | None = None
    ttm_fcf: Decimal | None = None
    ttm_sbc: Decimal | None = None
    ttm_true_fcf: Decimal | None = None
    ttm_buybacks: Decimal | None = None
    ttm_dividends: Decimal | None = None
    operating_margin_pct: Decimal | None = None
    ttm_pe: Decimal | None = None
    ttm_p_fcf: Decimal | None = None
    ttm_p_true_fcf: Decimal | None = None


class MetricPercentileResult(BaseModel):
    """Deterministic historical percentile & 4-band valuation calculation for one metric."""

    metric: str
    current_value: Decimal | None = None
    percentile_num: Decimal | None = None
    percentile_confidence: Literal["HIGH", "LOW", "MISSING"] = "MISSING"
    window_start_quarter: str | None = None
    window_quarters: int = 0
    near_boundary: bool = False  # 28% - 32% hysteresis band
    median_value: Decimal | None = None
    mean_value: Decimal | None = None
    p20_multiple: Decimal | None = None
    p30_multiple: Decimal | None = None
    p45_multiple: Decimal | None = None
    p65_multiple: Decimal | None = None
    p85_multiple: Decimal | None = None
    p90_multiple: Decimal | None = None
    discount_vs_mean_pct: Decimal | None = None
    deep_buy_low_price: Decimal | None = None
    buy_zone_price_30pct: Decimal | None = None
    starter_buy_high_price: Decimal | None = None
    fair_value_mid_price: Decimal | None = None
    fair_value_high_price: Decimal | None = None
    trim_zone_low_price: Decimal | None = None
    trim_zone_high_price: Decimal | None = None
    note: str = ""


class CapitalEfficiencyMetrics(BaseModel):
    """US Equity Pillar 1: ROE, ROIC, and Operating Margin cyclicality check."""

    roe_ttm_pct: Decimal | None = None
    roic_ttm_pct: Decimal | None = None
    roe_history_pct: dict[str, Decimal] = Field(default_factory=dict)
    roic_history_pct: dict[str, Decimal] = Field(default_factory=dict)
    operating_margin_ttm_pct: Decimal | None = None
    operating_margin_10y_percentile: Decimal | None = None
    cyclical_peak_warning: bool = False  # operating margin >= 80th percentile
    capital_efficiency_note: str = ""


class ShareholderReturnMetrics(BaseModel):
    """US Equity Pillar 3: True Buyback (Buyback - SBC), True FCF, and Share Count trend."""

    ttm_ocf: Decimal | None = None
    ttm_capex: Decimal | None = None
    ttm_fcf: Decimal | None = None
    ttm_sbc: Decimal | None = None
    ttm_true_fcf: Decimal | None = None  # FCF - SBC
    sbc_pct_of_fcf: Decimal | None = None
    ttm_gross_buybacks: Decimal | None = None
    ttm_true_buybacks: Decimal | None = None  # Gross Buybacks - SBC
    ttm_dividends_paid: Decimal | None = None
    net_shareholder_yield_pct: Decimal | None = None  # (True Buybacks + Dividends) / Market Cap
    diluted_shares_latest: Decimal | None = None
    net_share_change_3y_pct: Decimal | None = None  # Total % change over ~3Y (negative = shrinking)
    share_count_3y_cagr_pct: Decimal | None = None
    net_share_change_5y_pct: Decimal | None = None
    dilution_status: Literal["SHRINKING", "FLAT", "DILUTING", "UNKNOWN"] = "UNKNOWN"
    cash_flow_health_tag: Literal[
        "HEALTHY",
        "EXPANSION_CAPEX_WATCH",
        "SBC_HEAVY_DILUTION",
        "OCF_DETERIORATING",
        "UNKNOWN",
    ] = "UNKNOWN"


class GuidanceAndEstimateMetrics(BaseModel):
    """US Equity Pillar 2: Forward PE, Earnings Surprises, and Analyst Estimate Trend."""

    forward_pe: Decimal | None = None
    forward_eps: Decimal | None = None
    trailing_eps: Decimal | None = None
    implied_eps_growth_pct: Decimal | None = None
    analyst_target_mean: Decimal | None = None
    recent_eps_surprises_pct: list[dict[str, str | float | None]] = Field(default_factory=list)
    eps_revision_trend: Literal["UP", "FLAT", "DOWN", "UNKNOWN"] = "UNKNOWN"
    suggested_guidance_trend: Literal["RAISED", "INLINE", "CUT", "MISSING"] = "MISSING"
    note: str = ""


class AbsoluteSanityMetrics(BaseModel):
    """Absolute opportunity cost vs 10Y US Treasury (FRED DGS10) and 5Y implied IRR."""

    risk_free_10y_yield_pct: Decimal | None = None
    earnings_yield_pct: Decimal | None = None
    fcf_yield_pct: Decimal | None = None
    true_fcf_yield_pct: Decimal | None = None
    spread_vs_10y_pct: Decimal | None = None
    estimated_5y_irr_pct: Decimal | None = None
    irr_assumptions: str = ""
    absolute_sanity_passed: bool = True
    note: str = ""


class ResearchPack(BaseModel):
    """Complete Layer 1 stateless PIT quantitative dossier payload for a single ticker."""

    ticker: str
    cik: str | None = None
    as_of: date
    current_price: Decimal | None = None
    market_cap: Decimal | None = None
    latest_filing_form: str | None = None
    latest_filed_date: date | None = None
    latest_fiscal_end: date | None = None
    has_12b25_late_filing: bool = False
    form_12b25_alerts: list[str] = Field(default_factory=list)
    hard_red_flags: list[str] = Field(default_factory=list)
    ttm_pe_valuation: MetricPercentileResult = Field(
        default_factory=lambda: MetricPercentileResult(metric="TTM P/E")
    )
    p_fcf_valuation: MetricPercentileResult = Field(
        default_factory=lambda: MetricPercentileResult(metric="P/FCF")
    )
    p_true_fcf_valuation: MetricPercentileResult = Field(
        default_factory=lambda: MetricPercentileResult(metric="P/True FCF (FCF-SBC)")
    )
    capital_efficiency: CapitalEfficiencyMetrics = Field(
        default_factory=CapitalEfficiencyMetrics
    )
    shareholder_return: ShareholderReturnMetrics = Field(
        default_factory=ShareholderReturnMetrics
    )
    guidance_and_estimates: GuidanceAndEstimateMetrics = Field(
        default_factory=GuidanceAndEstimateMetrics
    )
    absolute_sanity: AbsoluteSanityMetrics = Field(default_factory=AbsoluteSanityMetrics)
    pit_history_quarters: int = 0
    pit_recent_points: list[PITQuarterlyPoint] = Field(default_factory=list)
    data_warnings: list[str] = Field(default_factory=list)


class FilingSectionSlice(BaseModel):
    """Single sliced section from an SEC 10-K/10-Q/8-K filing."""

    section_key: str
    title: str
    char_count: int
    approx_tokens: int
    truncated: bool = False
    content: str


class FilingSliceResult(BaseModel):
    """Result of slicing an SEC filing on demand to prevent context bloat."""

    ticker: str
    cik: str | None = None
    as_of: date
    form_type: str
    filing_date: date | None = None
    accession_number: str = ""
    source_url: str = ""
    total_document_chars: int = 0
    slices: list[FilingSectionSlice] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class IndustryEtfMomentum(BaseModel):
    """Relative strength and drawdown snapshot for a broad sector ETF vs benchmark."""

    etf_symbol: str
    benchmark_symbol: str = "VOO"
    current_price: Decimal | None = None
    return_3m_pct: Decimal | None = None
    return_6m_pct: Decimal | None = None
    return_1y_pct: Decimal | None = None
    excess_3m_vs_bench_pct: Decimal | None = None
    excess_6m_vs_bench_pct: Decimal | None = None
    excess_1y_vs_bench_pct: Decimal | None = None
    drawdown_52w_pct: Decimal | None = None
    forward_pe: Decimal | None = None


class IndustryPeerMetric(BaseModel):
    """Compact profit-pool and estimate-revision row for a single industry peer."""

    ticker: str
    name: str = ""
    current_price: Decimal | None = None
    market_cap_b: Decimal | None = None
    revenue_growth_yoy_pct: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    operating_margin_pct: Decimal | None = None
    roe_pct: Decimal | None = None
    fcf_margin_pct: Decimal | None = None
    forward_pe: Decimal | None = None
    eps_revision_trend: Literal["UP", "FLAT", "DOWN", "UNKNOWN"] = "UNKNOWN"


class IndustryPulseReport(BaseModel):
    """Low-complexity Layer 1 industry trend snapshot (PRD v1.8 MVP)."""

    etf_symbol: str
    benchmark_symbol: str = "VOO"
    as_of: date
    etf_momentum: IndustryEtfMomentum
    peers: list[IndustryPeerMetric] = Field(default_factory=list)
    median_revenue_growth_pct: Decimal | None = None
    median_operating_margin_pct: Decimal | None = None
    median_roe_pct: Decimal | None = None
    median_fcf_margin_pct: Decimal | None = None
    median_forward_pe: Decimal | None = None
    consensus_pulse: Literal[
        "BROAD_UPGRADE", "MIXED_DIVERGENT", "BROAD_DOWNGRADE", "UNKNOWN"
    ] = "UNKNOWN"
    suggested_trend_regime: Literal[
        "STRUCTURAL_TAILWIND",
        "CYCLICAL_BOTTOMING",
        "PEAK_OVERHEATED",
        "STRUCTURAL_HEADWIND",
        "UNKNOWN",
    ] = "UNKNOWN"
    trend_rationale: str = ""
    warnings: list[str] = Field(default_factory=list)
