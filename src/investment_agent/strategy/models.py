"""Pydantic models for Step A flexible DCA routing and 5/25 threshold rebalancing."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field

from investment_agent.data_sources.macro_signals import MacroTriFactorSnapshot


class SleeveDriftStatus(StrEnum):
    """5/25 threshold rebalancing status for a strategic sleeve."""

    ON_TARGET = "On Target"
    UNDERWEIGHT_BREACH = "Underweight Breach"
    OVERWEIGHT_BREACH = "Overweight Breach"


class ShieldRegime(StrEnum):
    """Scheme 5+3 Tri-Factor SGOV Shield operating state."""

    NORMAL_HOLD = "NORMAL_HOLD"
    REFILL_SHIELD = "REFILL_SHIELD"
    RECOVERY_HOLD = "RECOVERY_HOLD"
    DEPLOY_T1 = "DEPLOY_T1"
    DEPLOY_T2 = "DEPLOY_T2"


class DCARoutingLine(BaseModel):
    """Single ETF allocation line within a monthly DCA routing plan."""

    symbol: str
    target_pct: Decimal
    actual_pct: Decimal
    deficit_pct: Decimal
    regime_multiplier: Decimal = Decimal("1.00")
    regime_note: str = "Neutral (1.00x)"
    allocated_usd: Decimal


class ShieldDeploymentPlan(BaseModel):
    """Deterministic Scheme 5+3 tri-factor SGOV shield evaluation and crisis routing plan."""

    as_of: datetime
    execution_mode: str = "RECOMMEND_ONLY"
    enabled: bool = True
    regime: ShieldRegime
    macro_signals: MacroTriFactorSnapshot
    shield_target_pct: Decimal
    shield_actual_pct: Decimal
    operational_floor_pct: Decimal
    shield_value_usd: Decimal
    deployable_shield_usd: Decimal
    recommended_deploy_usd: Decimal = Decimal("0.00")
    deploy_fraction_pct: Decimal = Decimal("0")
    refill_gate_open: bool = True
    refill_paused: bool = False
    triggered_conditions: list[str] = Field(default_factory=list)
    suppressed_conditions: list[str] = Field(default_factory=list)
    deployment_lines: list[DCARoutingLine] = Field(default_factory=list)
    headline: str = ""
    notes: list[str] = Field(default_factory=list)

    @property
    def is_actionable_deployment(self) -> bool:
        """Return True when T1/T2 crisis deployment is active with positive deployable capital."""
        return (
            self.regime in {ShieldRegime.DEPLOY_T1, ShieldRegime.DEPLOY_T2}
            and self.recommended_deploy_usd > Decimal("0")
        )


class DCARoutingPlan(BaseModel):
    """Deterministic monthly DCA routing output (PRD v1.4 §5.1 + Scheme 5+3 Shield)."""

    as_of: datetime
    active_preset: str
    total_amount_usd: Decimal
    cash_floor_priority_triggered: bool = False
    lines: list[DCARoutingLine] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    shield_plan: ShieldDeploymentPlan | None = None


class RebalanceSleeveCheck(BaseModel):
    """Drift evaluation for a single strategic sleeve under the 5/25 rule."""

    sleeve: str
    role: str
    target_pct: Decimal
    actual_pct: Decimal
    drift_pct: Decimal
    tolerance_band_pct: Decimal
    lower_bound_pct: Decimal
    upper_bound_pct: Decimal
    status: SleeveDriftStatus
    proxy_breakdown: dict[str, Decimal] = Field(default_factory=dict)


class RebalanceReport(BaseModel):
    """Portfolio-wide 5/25 rebalancing and prohibited-asset check (PRD v1.4 §5.2)."""

    as_of: datetime
    active_preset: str
    net_liquidation_value: Decimal
    needs_rebalance: bool = False
    sleeves: list[RebalanceSleeveCheck] = Field(default_factory=list)
    prohibited_holdings: dict[str, Decimal] = Field(default_factory=dict)
    prohibited_total_pct: Decimal = Decimal("0")
    action_items: list[str] = Field(default_factory=list)
