"""Deterministic override evaluation with hard P0/P2 INVALIDATED safety guardrails."""

from __future__ import annotations

from datetime import date

from investment_agent.knowledge.models import (
    OverrideEvaluation,
    OverrideStatus,
    ScopedOverride,
)
from investment_agent.pdi.models import (
    FundamentalsStatus,
    PDIRecommendation,
    ResolutionPriority,
)


def validate_override_ttl(override: ScopedOverride, *, max_ttl_days: int = 180) -> None:
    """Enforce configurable max TTL (capped at <=180d default) on a ScopedOverride."""
    ttl = (override.expires_at - override.created_at).days
    if ttl < 0:
        raise ValueError("ScopedOverride expires_at cannot precede created_at.")
    if ttl > max_ttl_days:
        raise ValueError(
            f"ScopedOverride {override.id} TTL {ttl}d exceeds configured max {max_ttl_days}d."
        )


def evaluate_override_for_recommendation(
    override: ScopedOverride,
    rec: PDIRecommendation,
    *,
    as_of_date: date,
    max_ttl_days: int = 180,
) -> OverrideEvaluation:
    """Evaluate whether a ScopedOverride suppresses ``rec`` or triggers an auto-wakeup."""
    if override.status != OverrideStatus.ACTIVE:
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=override.status,
            is_suppressed=False,
            note=f"Override status is {override.status.value}.",
        )

    if as_of_date > override.expires_at:
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.EXPIRED,
            is_suppressed=False,
            days_remaining=(override.expires_at - as_of_date).days,
            invalidation_reason=(
                f"Override {override.id} expired on {override.expires_at.isoformat()}."
            ),
            note=f"OVERRIDE EXPIRED: {override.id} expired on {override.expires_at.isoformat()}.",
        )

    ttl_days = (override.expires_at - override.created_at).days
    if ttl_days > max_ttl_days:
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.INVALIDATED,
            is_suppressed=False,
            invalidation_reason=f"Override TTL {ttl_days}d exceeds max {max_ttl_days}d.",
            note=f"OVERRIDE INVALIDATED: TTL {ttl_days}d > {max_ttl_days}d.",
        )

    # Hard safety invariant: NEVER silence P0 or P2 INVALIDATED
    if rec.resolution_priority == ResolutionPriority.P0:
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.INVALIDATED,
            is_suppressed=False,
            invalidation_reason="P0 Data Quality Gate cannot be suppressed by override.",
            note="OVERRIDE BLOCKED: P0 Data Quality Gate cannot be silenced.",
        )

    if (
        rec.fundamentals_status == FundamentalsStatus.INVALIDATED
        or (
            rec.satellite_gate is not None
            and rec.satellite_gate.value in {"CIRCUIT_BREAKER_HOLD", "EXIT_KILL_CRITERIA"}
        )
    ):
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.INVALIDATED,
            is_suppressed=False,
            invalidation_reason=(
                "P2 INVALIDATED / CIRCUIT_BREAKER_HOLD / EXIT_KILL_CRITERIA "
                "cannot be suppressed by override."
            ),
            note="OVERRIDE INVALIDATED: P2 circuit breaker / kill-criteria forces wake-up.",
        )

    triggers = override.invalidation_triggers
    if triggers.max_weight_pct is not None and rec.portfolio_weight_pct > triggers.max_weight_pct:
        msg = (
            f"weight {rec.portfolio_weight_pct}% exceeded max_weight_pct "
            f"{triggers.max_weight_pct}%"
        )
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.INVALIDATED,
            is_suppressed=False,
            invalidation_reason=msg,
            note=f"OVERRIDE INVALIDATED ({override.id}): {msg}.",
        )

    if (
        triggers.price_below is not None
        and rec.current_price > 0
        and rec.current_price < triggers.price_below
    ):
        msg = f"price ${rec.current_price} fell below price_below ${triggers.price_below}"
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.INVALIDATED,
            is_suppressed=False,
            invalidation_reason=msg,
            note=f"OVERRIDE INVALIDATED ({override.id}): {msg}.",
        )

    if triggers.price_above is not None and rec.current_price > triggers.price_above:
        msg = f"price ${rec.current_price} rose above price_above ${triggers.price_above}"
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.INVALIDATED,
            is_suppressed=False,
            invalidation_reason=msg,
            note=f"OVERRIDE INVALIDATED ({override.id}): {msg}.",
        )

    if (
        triggers.require_fundamentals_healthy
        and rec.fundamentals_status != FundamentalsStatus.HEALTHY
    ):
        msg = f"fundamentals status became {rec.fundamentals_status.value}"
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.INVALIDATED,
            is_suppressed=False,
            invalidation_reason=msg,
            note=f"OVERRIDE INVALIDATED ({override.id}): {msg}.",
        )

    days_rem = (override.expires_at - as_of_date).days
    expiring_soon = days_rem <= 7
    action_match = rec.display_signal in override.suppressed_actions
    rule_match = (
        not override.rule_code
        or not rec.rule_code
        or override.rule_code == rec.rule_code
    )

    if action_match and rule_match:
        return OverrideEvaluation(
            override_id=override.id,
            symbol=override.symbol,
            reason=override.reason,
            rule_code=override.rule_code,
            expires_at=override.expires_at,
            effective_status=OverrideStatus.ACTIVE,
            is_suppressed=True,
            days_remaining=days_rem,
            expiring_soon=expiring_soon,
            note=(
                f"Suppressed by {override.id} until {override.expires_at.isoformat()} "
                f"({override.rejection_category.value}, {days_rem}d left)"
            ),
        )

    return OverrideEvaluation(
        override_id=override.id,
        symbol=override.symbol,
        reason=override.reason,
        rule_code=override.rule_code,
        expires_at=override.expires_at,
        effective_status=OverrideStatus.ACTIVE,
        is_suppressed=False,
        days_remaining=days_rem,
        expiring_soon=expiring_soon,
        note="",
    )
