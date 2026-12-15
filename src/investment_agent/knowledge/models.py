"""Pydantic models for lean Compound Knowledge, overrides, and ledgers (PRD v1.5 PR-3)."""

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
    """Structured rejection categorization for decision attribution."""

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
        forbidden = {"P0", "P0_BLOCK", "P2_THESIS_INVALIDATED"}
        if any(a.strip().upper() in forbidden for a in self.suppressed_actions):
            raise ValueError(
                "Overrides are strictly forbidden from suppressing P0 or P2 INVALIDATED."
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


class RecommendationLedgerEntry(BaseModel):
    """Daily deduplicated PDI recommendation snapshot for future attribution."""

    rec_id: str
    as_of_date: date
    symbol: str
    action: str
    resolution_priority: str
    rule_code: str = ""
    price_at_rec: Decimal
    benchmark_symbol: str = "VOO"
    benchmark_price_at_rec: Decimal | None = None
    margin_of_safety_pct: Decimal | None = None
    valuation_regime: str = ""
    technical_regime: str = ""
    confidence: str = "medium"
    conflict_note: str = ""


class DossierSummary(BaseModel):
    """Lightweight summary parsed from knowledge/dossiers/<TICKER>.md."""

    symbol: str
    status: str = "healthy"
    one_line_thesis: str = ""
    last_reviewed: date | None = None
    next_review_after: date | None = None
    tags: list[str] = Field(default_factory=list)


class LessonCard(BaseModel):
    """Distilled cross-ticker lesson parsed from knowledge/lessons/<slug>.md."""

    id: str
    title: str
    status: str = "draft"
    confidence: str = "medium"
    applies_to_tags: list[str] = Field(default_factory=list)
    applies_to_rules: list[str] = Field(default_factory=list)
    summary: str = ""
    review_after: date | None = None


class ReviewTrigger(BaseModel):
    """Read-only attention banner surfaced in daily briefings."""

    trigger_type: str
    severity: str = "warning"
    symbol: str | None = None
    message: str


class SignalVerdict(StrEnum):
    """Objective post-horizon outcome verdict for a historical recommendation."""

    VALIDATED = "validated"
    FALSIFIED = "falsified"
    MISSED_UPSIDE = "missed_upside"
    INCONCLUSIVE = "inconclusive"


class OutcomeRecord(BaseModel):
    """30/90/180-day quantitative attribution record in outcomes.jsonl."""

    outcome_id: str
    rec_id: str
    symbol: str
    action: str
    rule_code: str = ""
    horizon_days: int
    evaluated_at: date
    price_at_rec: Decimal
    price_at_eval: Decimal
    abs_return_pct: Decimal
    benchmark_symbol: str = "VOO"
    benchmark_return_pct: Decimal
    excess_return_pct: Decimal
    signal_verdict: SignalVerdict
    user_decision_state: str = ""


class RulePatternStat(BaseModel):
    """Aggregated rejection and outcome stats per rule_code / symbol."""

    rule_code: str
    symbol: str | None = None
    rejection_count: int = 0
    validated_count: int = 0
    falsified_count: int = 0
    missed_upside_count: int = 0
    inconclusive_count: int = 0


class PatternReport(BaseModel):
    """Structured diagnostic report consumed by Retrospective & Weekly Co-Creation Skill."""

    as_of_date: date
    pending_outcomes_count: int = 0
    stale_dossiers: list[str] = Field(default_factory=list)
    stale_lessons: list[str] = Field(default_factory=list)
    repeated_rejections: list[RulePatternStat] = Field(default_factory=list)
    rule_outcome_stats: list[RulePatternStat] = Field(default_factory=list)
    woken_or_expiring_overrides: list[str] = Field(default_factory=list)
    suggested_weekly_topics: list[str] = Field(default_factory=list)


class IndustryTrackSummary(BaseModel):
    """Lightweight metadata parsed from knowledge/industries/<slug>.md."""

    slug: str
    name: str
    status: str = "active"
    started_at: date | None = None
    next_review_after: date | None = None
    etf_proxies: list[str] = Field(default_factory=list)
    candidate_leaders: list[str] = Field(default_factory=list)


class KnowledgeStatusSummary(BaseModel):
    """Health summary for `invest-agent knowledge-status`."""

    as_of_date: date
    active_overrides_count: int = 0
    expiring_or_woken_overrides_count: int = 0
    recommendations_count: int = 0
    outcomes_count: int = 0
    pending_outcomes_count: int = 0
    decision_logs_count: int = 0
    dossiers_count: int = 0
    lessons_count: int = 0
    industries_count: int = 0
    review_triggers: list[ReviewTrigger] = Field(default_factory=list)


class KnowledgeContext(BaseModel):
    """Aggregated read-only knowledge context for PDI & daily briefing rendering."""

    active_overrides: list[OverrideEvaluation] = Field(default_factory=list)
    woken_overrides: list[OverrideEvaluation] = Field(default_factory=list)
    review_triggers: list[ReviewTrigger] = Field(default_factory=list)
    dossier_summaries: dict[str, DossierSummary] = Field(default_factory=dict)
    matched_lessons: dict[str, list[LessonCard]] = Field(default_factory=dict)
