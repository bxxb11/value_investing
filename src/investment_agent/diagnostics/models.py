"""Pydantic models for PRD v1.3 §9 Valuation & Technical Regime Diagnostics."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field


class ConfidenceLevel(StrEnum):
    """Diagnostic confidence rating."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ValuationRegime(StrEnum):
    """Historical P/E & ERP valuation classification."""

    UNDERVALUED = "Undervalued"
    FAIR = "Fair"
    OVERVALUED = "Overvalued"
    UNKNOWN = "Unknown"


class TechnicalRegime(StrEnum):
    """Multi-timeframe technical momentum & mean-reversion classification."""

    OVERSOLD = "Oversold"
    WEAK = "Weak"
    NEUTRAL = "Neutral"
    STRONG = "Strong"
    OVERBOUGHT = "Overbought"


class DCAPacingAction(StrEnum):
    """P4 DCA execution pacing guidance (never overrides P1-P3)."""

    ACCELERATE_DCA = "Accelerate DCA"
    NORMAL_DCA = "Normal DCA"
    BASE_DCA_ONLY = "Base DCA Only (No Lump-Sum)"
    FREEZE_CHECK_IPS = "Freeze / Check IPS"


class HistoricalPEStats(BaseModel):
    """Rolling 5Y or 10Y historical P/E statistical summary."""

    window_years: int
    sample_count: int = 0
    current_pe: float | None = None
    median_pe: float | None = None
    mean_pe: float | None = None
    std_pe: float | None = None
    percentile: float | None = None
    band_minus_2sigma: float | None = None
    band_minus_1sigma: float | None = None
    band_plus_1sigma: float | None = None
    band_plus_2sigma: float | None = None
    z_score: float | None = None


class OutlierCompany(BaseModel):
    """Excluded constituent in Clean P/E calculation with attribution."""

    symbol: str
    weight_pct: float
    trailing_pe: float | None = None
    forward_pe: float | None = None
    reason_category: str
    impact_note: str


class ValuationMetrics(BaseModel):
    """Valuation multiples, ERP, and historical percentile context."""

    symbol: str
    asset_class: str = "ETF"
    current_price: Decimal = Decimal("0")
    trailing_pe: float | None = None
    forward_pe: float | None = None
    raw_trailing_pe: float | None = None
    raw_forward_pe: float | None = None
    clean_trailing_pe: float | None = None
    clean_forward_pe: float | None = None
    recommended_pe_version: str = "raw"
    version_recommendation_reason: str = ""
    excluded_outliers: list[OutlierCompany] = Field(default_factory=list)
    implied_growth_pct: float | None = None
    earnings_yield_pct: float | None = None
    treasury_10y_pct: float | None = None
    erp_pct: float | None = None
    pe_5y: HistoricalPEStats | None = None
    pe_10y: HistoricalPEStats | None = None
    dividend_yield_pct: float | None = None
    dividend_yield_5y_percentile: float | None = None
    ev_to_ebitda: float | None = None
    price_to_fcf: float | None = None
    etf_coverage_pct: float | None = None
    true_fund_coverage_pct: float | None = None
    methodology: str = ""
    valuation_regime: ValuationRegime = ValuationRegime.UNKNOWN


class TechnicalAndSentimentMetrics(BaseModel):
    """Multi-timeframe technical indicators + macro/options sentiment."""

    symbol: str
    rsi_daily_14: float | None = None
    rsi_weekly_14: float | None = None
    sma_200: float | None = None
    dist_200dma_pct: float | None = None
    dist_200dma_zscore: float | None = None
    bollinger_pct_b: float | None = None
    drawdown_52w_pct: float | None = None
    vix: float | None = None
    put_call_ratio: float | None = None
    iv_rank: float | None = None
    technical_regime: TechnicalRegime = TechnicalRegime.NEUTRAL
    macro_sentiment_note: str = ""


class TickerDiagnostic(BaseModel):
    """Complete PRD v1.3 §9 diagnostic output for a single ETF or stock."""

    symbol: str
    as_of: datetime
    valuation: ValuationMetrics
    technicals: TechnicalAndSentimentMetrics
    regime_label: str
    dca_pacing: DCAPacingAction
    triggers_pre_trade_challenge: bool = False
    data_sources: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM
    warnings: list[str] = Field(default_factory=list)
    summary: str = ""


class DiagnosticsReport(BaseModel):
    """Aggregated diagnostic report for default watchlist + portfolio holdings."""

    as_of: datetime
    watchlist: list[str] = Field(default_factory=list)
    treasury_10y_pct: float | None = None
    vix: float | None = None
    put_call_ratio: float | None = None
    diagnostics: list[TickerDiagnostic] = Field(default_factory=list)
