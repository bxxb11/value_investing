"""Pydantic models for Step A flexible DCA routing and 5/25 threshold rebalancing."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field


class SleeveDriftStatus(StrEnum):
    """5/25 threshold rebalancing status for a strategic sleeve."""

    ON_TARGET = "On Target"
    UNDERWEIGHT_BREACH = "Underweight Breach"
    OVERWEIGHT_BREACH = "Overweight Breach"


class DCARoutingLine(BaseModel):
    """Single ETF allocation line within a monthly DCA routing plan."""

    symbol: str
    target_pct: Decimal
    actual_pct: Decimal
    deficit_pct: Decimal
    regime_multiplier: Decimal = Decimal("1.00")
    regime_note: str = "Neutral (1.00x)"
    allocated_usd: Decimal


class DCARoutingPlan(BaseModel):
    """Deterministic monthly DCA routing output (PRD v1.4 §5.1)."""

    as_of: datetime
    active_preset: str
    total_amount_usd: Decimal
    cash_floor_priority_triggered: bool = False
    lines: list[DCARoutingLine] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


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
