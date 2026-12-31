"""Models for PRD v1.6 deterministic P0-P2 + 4-state satellite gate engine."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field


class PDIAction(StrEnum):
    """Action classification for Core ETFs and prohibited assets."""

    STRONG_BUY = "Strong Buy"
    ACCUMULATE = "Accumulate"
    HOLD = "Hold"
    TRIM = "Trim"
    EXIT_REVIEW = "Exit / Review"


class SatelliteGateStatus(StrEnum):
    """Locked deterministic lifecycle gate for satellite equities (PRD v1.6.1–v1.8)."""

    CIRCUIT_BREAKER_HOLD = "CIRCUIT_BREAKER_HOLD"
    EXIT_KILL_CRITERIA = "EXIT_KILL_CRITERIA"
    GRAY_DATA_MISSING = "GRAY_DATA_MISSING"
    PROFIT_TAKE_TRIM = "PROFIT_TAKE_TRIM"
    YELLOW_ANTI_FOMO = "YELLOW_ANTI_FOMO"
    GREEN_STARTER = "GREEN_STARTER"
    GREEN_BUY_ZONE = "GREEN_BUY_ZONE"


class ResolutionPriority(StrEnum):
    """Deterministic conflict resolution tiers."""

    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class FundamentalsStatus(StrEnum):
    """Fundamental thesis health classification."""

    HEALTHY = "healthy"
    WATCH = "watch"
    DETERIORATING = "deteriorating"
    INVALIDATED = "invalidated"
    UNKNOWN = "unknown"


class ConfidenceLevel(StrEnum):
    """Recommendation confidence rating."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ThesisRecord(BaseModel):
    """Tracked investment thesis metadata (legacy / optional override input)."""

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
    """Bear/Base/Bull intrinsic valuation anchor."""

    symbol: str
    bear_value: Decimal
    base_value: Decimal
    bull_value: Decimal
    assumptions_stale: bool = False
    as_of: date | None = None
    source_ref: str = ""


class P1Alert(BaseModel):
    """Independent P1 hard-constraint alert banner (never overwrites satellite gate)."""

    symbol: str
    alert_type: str
    message: str


class PDIRecommendation(BaseModel):
    """Standardized evaluation output for a held or watchlist asset (PRD v1.6.1–v1.8)."""

    symbol: str
    current_price: Decimal
    is_watchlist: bool = False
    bear_value: Decimal | None = None
    base_value: Decimal | None = None
    bull_value: Decimal | None = None
    deep_buy_low_price: Decimal | None = None
    buy_zone_price: Decimal | None = None
    starter_buy_price: Decimal | None = None
    fair_value_mid_price: Decimal | None = None
    fair_value_high_price: Decimal | None = None
    trim_zone_price: Decimal | None = None
    estimated_5y_irr_pct: Decimal | None = None
    percentile_confidence: str = ""
    margin_of_safety_pct: Decimal | None = None
    fundamentals_status: FundamentalsStatus
    portfolio_weight_pct: Decimal = Decimal("0.00")
    action: PDIAction | None = None
    satellite_gate: SatelliteGateStatus | None = None
    sizing_hint: str = ""
    tranche_budget_usd: Decimal | None = None
    industry_slug: str = ""
    industry_trend_regime: str = ""
    industry_context_note: str = ""
    circuit_breaker_reasons: list[str] = Field(default_factory=list)
    unfreeze_conditions: list[str] = Field(default_factory=list)
    p1_alerts: list[str] = Field(default_factory=list)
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

    @property
    def display_signal(self) -> str:
        """Return the primary signal label (lifecycle gate for satellites, action for ETFs)."""
        if self.satellite_gate is not None:
            return self.satellite_gate.value
        if self.action is not None:
            return self.action.value
        return "Hold"

    @property
    def is_buy_signal(self) -> bool:
        """Return True for deep-value or starter buy-zone satellite gates."""
        return self.satellite_gate in {
            SatelliteGateStatus.GREEN_BUY_ZONE,
            SatelliteGateStatus.GREEN_STARTER,
        }

    @property
    def compact_valuation_band(self) -> str:
        """Return compact single-line valuation band summary omitting unset tiers."""
        parts: list[str] = []
        if self.buy_zone_price is not None:
            parts.append(f"深买<${self.buy_zone_price:.0f}")
            if self.starter_buy_price is not None:
                parts.append(f"合理${self.buy_zone_price:.0f}-${self.starter_buy_price:.0f}")
        elif self.starter_buy_price is not None:
            parts.append(f"合理<${self.starter_buy_price:.0f}")
        if self.fair_value_mid_price is not None:
            parts.append(f"中枢${self.fair_value_mid_price:.0f}")
        if self.trim_zone_price is not None:
            parts.append(f"泡沫>${self.trim_zone_price:.0f}")
        return " | ".join(parts)


class PDIRunResult(BaseModel):
    """Complete evaluation output for a portfolio snapshot and watched dossiers."""

    as_of: datetime
    blocked_by_dq: bool = False
    dq_block_reasons: list[str] = Field(default_factory=list)
    ips_warnings: list[str] = Field(default_factory=list)
    p1_alerts: list[P1Alert] = Field(default_factory=list)
    drawdown_review_triggered: bool = False
    recommendations: list[PDIRecommendation] = Field(default_factory=list)
