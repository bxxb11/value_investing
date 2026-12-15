"""Models for P0-P4 Portfolio Decision Intelligence (PRD §4)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field


class PDIAction(StrEnum):
    """Five-tier PDI action classification from PRD §4.1."""

    STRONG_BUY = "Strong Buy"
    ACCUMULATE = "Accumulate"
    HOLD = "Hold"
    TRIM = "Trim"
    EXIT_REVIEW = "Exit / Review"


class ResolutionPriority(StrEnum):
    """Deterministic conflict resolution tiers from PRD §4.2."""

    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"
    P4 = "P4"


class FundamentalsStatus(StrEnum):
    """Fundamental thesis health classification."""

    HEALTHY = "healthy"
    WATCH = "watch"
    DETERIORATING = "deteriorating"
    INVALIDATED = "invalidated"


class SentimentSignal(StrEnum):
    """Auxiliary P4 sentiment state (never overrides P1-P3)."""

    BEARISH = "bearish"
    NEUTRAL = "neutral"
    BULLISH = "bullish"
    UNAVAILABLE = "unavailable"


class ConfidenceLevel(StrEnum):
    """Recommendation confidence rating."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ThesisRecord(BaseModel):
    """Tracked investment thesis and quality grades for a ticker."""

    symbol: str
    status: FundamentalsStatus = FundamentalsStatus.HEALTHY
    thesis_summary: str = ""
    moat_width: str | None = None
    earnings_quality_grade: str | None = None
    capital_allocation_grade: str | None = None
    kill_criteria: list[str] = Field(default_factory=list)
    as_of: date | None = None
    last_reviewed: date | None = None


class ValuationAnchor(BaseModel):
    """Bear/Base/Bull intrinsic valuation anchor per PRD §4.2 & §5.2."""

    symbol: str
    bear_value: Decimal
    base_value: Decimal
    bull_value: Decimal
    assumptions_stale: bool = False
    as_of: date | None = None
    source_ref: str = ""


class PDIRecommendation(BaseModel):
    """Standardized PDI recommendation output satisfying all PRD §4.3 fields."""

    symbol: str
    current_price: Decimal
    bear_value: Decimal | None = None
    base_value: Decimal | None = None
    bull_value: Decimal | None = None
    margin_of_safety_pct: Decimal | None = None
    fundamentals_status: FundamentalsStatus
    sentiment: SentimentSignal = SentimentSignal.UNAVAILABLE
    portfolio_weight_pct: Decimal = Decimal("0.00")
    action: PDIAction
    resolution_priority: ResolutionPriority
    conflict_resolution_note: str = ""
    evidence: list[str] = Field(default_factory=list)
    core_risks: list[str] = Field(default_factory=list)
    confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM
    re_eval_trigger: str = ""
    requires_pre_trade_challenge: bool = False
    assumptions_stale: bool = False
    rule_code: str = ""
    active_override_id: str | None = None
    override_status_note: str = ""
    as_of: datetime


class PDIRunResult(BaseModel):
    """Complete PDI evaluation output for a portfolio snapshot."""

    as_of: datetime
    blocked_by_dq: bool = False
    dq_block_reasons: list[str] = Field(default_factory=list)
    ips_warnings: list[str] = Field(default_factory=list)
    drawdown_review_triggered: bool = False
    recommendations: list[PDIRecommendation] = Field(default_factory=list)
