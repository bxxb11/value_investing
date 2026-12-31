"""Minimalist Compound Knowledge models: Dossiers + Overrides (PRD v1.6)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field, model_validator


class OverrideScope(StrEnum):
    """Target surface for a scoped override."""

    PDI_ACTION = "pdi_action"
    REBALANCE_ALERT = "rebalance_alert"


class OverrideStatus(StrEnum):
    """Lifecycle state of a scoped override."""

    ACTIVE = "active"
    EXPIRED = "expired"
    INVALIDATED = "invalidated"
    CLOSED = "closed"


class RejectionCategory(StrEnum):
    """Structured rejection categorization."""

    TAX_TIMING = "tax_timing"
    VALUATION_MODEL_MISMATCH = "valuation_model_mismatch"
    THESIS_CONVICTION = "thesis_conviction"
    LIQUIDITY_NEED = "liquidity_need"
    OTHER = "other"


class InvalidationTriggers(BaseModel):
    """Quantitative auto-wake-up conditions that immediately invalidate an override."""

    max_weight_pct: Decimal | None = None
    price_below: Decimal | None = None
    price_above: Decimal | None = None
    require_fundamentals_healthy: bool = True

    @model_validator(mode="after")
    def _ensure_at_least_one_trigger(self) -> InvalidationTriggers:
        has_numeric = (
            self.max_weight_pct is not None
            or self.price_below is not None
            or self.price_above is not None
        )
        if not has_numeric and not self.require_fundamentals_healthy:
            raise ValueError(
                "ScopedOverride must configure at least one quantitative invalidation trigger "
                "or require_fundamentals_healthy=True."
            )
        return self


class ScopedOverride(BaseModel):
    """Time-bounded, trigger-guarded override suppressing repetitive daily noise."""

    id: str
    symbol: str
    scope: OverrideScope = OverrideScope.PDI_ACTION
    suppressed_actions: list[str] = Field(min_length=1)
    rule_code: str = ""
    reason: str
    rejection_category: RejectionCategory = RejectionCategory.OTHER
    decision_log_ref: str = ""
    created_at: date
    expires_at: date
    invalidation_triggers: InvalidationTriggers = Field(default_factory=InvalidationTriggers)
    status: OverrideStatus = OverrideStatus.ACTIVE

    @model_validator(mode="after")
    def _validate_guardrails(self) -> ScopedOverride:
        self.symbol = self.symbol.strip().upper()
        if not self.symbol:
            raise ValueError("ScopedOverride symbol cannot be empty.")
        if not self.reason.strip():
            raise ValueError("ScopedOverride reason cannot be empty.")
        if self.expires_at < self.created_at:
            raise ValueError("ScopedOverride expires_at must be on or after created_at.")
        if (self.expires_at - self.created_at).days > 180:
            raise ValueError(
                f"ScopedOverride TTL ({(self.expires_at - self.created_at).days}d) exceeds "
                "hard ceiling of 180 days."
            )
        forbidden = {
            "P0",
            "P0_BLOCK",
            "P2_THESIS_INVALIDATED",
            "CIRCUIT_BREAKER_HOLD",
            "EXIT_KILL_CRITERIA",
        }
        if any(a.strip().upper() in forbidden for a in self.suppressed_actions):
            raise ValueError(
                "Overrides are strictly forbidden from suppressing P0, P2 INVALIDATED, "
                "CIRCUIT_BREAKER_HOLD, or EXIT_KILL_CRITERIA."
            )
        return self


class OverrideEvaluation(BaseModel):
    """Runtime evaluation of a ScopedOverride against current portfolio state."""

    override_id: str
    symbol: str
    reason: str = ""
    rule_code: str = ""
    expires_at: date
    effective_status: OverrideStatus
    is_suppressed: bool = False
    days_remaining: int | None = None
    expiring_soon: bool = False
    invalidation_reason: str = ""
    note: str = ""


class UnfreezeCondition(BaseModel):
    """Symmetric objective milestone required to clear CIRCUIT_BREAKER_HOLD (PRD v1.6.1)."""

    condition: str
    status: str = "pending"
    verification_source: str = ""


class DossierSummary(BaseModel):
    """Dossier Frontmatter Contract parsed from knowledge/dossiers/<TICKER>.md (PRD v1.6–v1.8)."""

    symbol: str
    asset_track: str = "SATELLITE_STOCK"
    status: str = "healthy"
    one_line_thesis: str = ""
    profit_engine: str = ""
    effective_window_start: str = ""
    window_locked_in_dossier: bool = False
    primary_gate_metric: str = ""
    percentile_confidence: str = "MISSING"
    deep_buy_low_price: Decimal | None = None
    buy_zone_price: Decimal | None = None
    starter_buy_price: Decimal | None = None
    fair_value_mid_price: Decimal | None = None
    fair_value_high_price: Decimal | None = None
    trim_zone_price: Decimal | None = None
    estimated_5y_irr_pct: Decimal | None = None
    business_cyclicality: str = ""
    circuit_breaker_flags: list[str] = Field(default_factory=list)
    unfreeze_conditions: list[UnfreezeCondition] = Field(default_factory=list)
    kill_criteria_triggered: bool = False
    kill_criteria_reasons: list[str] = Field(default_factory=list)
    industry_slug: str = ""
    initial_target_weight_pct: Decimal | None = None
    research_signal: str = ""
    last_reviewed: date | None = None
    valid_until: date | None = None
    next_review_after: date | None = None
    guidance_trend: str = ""  # RAISED | INLINE | CUT | MISSING
    roic_ttm_pct: Decimal | None = None
    net_share_change_3y_pct: Decimal | None = None
    sbc_pct_of_fcf: Decimal | None = None
    red_team_status: str = ""  # PASSED | CONCERNS_UNRESOLVED | SKIPPED
    red_team_concerns: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    @property
    def pending_unfreeze_conditions(self) -> list[UnfreezeCondition]:
        """Return unfreeze milestones that have not yet been objectively cleared."""
        return [
            cond
            for cond in self.unfreeze_conditions
            if cond.status.strip().lower() != "cleared"
        ]


class ReviewTrigger(BaseModel):
    """Read-only attention banner surfaced in daily briefings."""

    trigger_type: str
    severity: str = "warning"
    symbol: str | None = None
    message: str


class IndustryTrackSummary(BaseModel):
    """Lightweight metadata parsed from knowledge/industries/<slug>.md."""

    slug: str
    name: str
    status: str = "active"
    trend_regime: str = "UNKNOWN"
    one_line_trend: str = ""
    started_at: date | None = None
    next_review_after: date | None = None
    etf_proxies: list[str] = Field(default_factory=list)
    candidate_leaders: list[str] = Field(default_factory=list)


class KnowledgeContext(BaseModel):
    """Aggregated read-only knowledge context for PDI & daily briefing rendering."""

    active_overrides: list[OverrideEvaluation] = Field(default_factory=list)
    woken_overrides: list[OverrideEvaluation] = Field(default_factory=list)
    review_triggers: list[ReviewTrigger] = Field(default_factory=list)
    dossier_summaries: dict[str, DossierSummary] = Field(default_factory=dict)
    industry_tracks: dict[str, IndustryTrackSummary] = Field(default_factory=dict)
