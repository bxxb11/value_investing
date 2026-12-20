"""Models for Step A pure-deficit DCA, 5/25 rebalancing, and 52W shield (PRD v1.6)."""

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


class ShieldRegime(StrEnum):
    """Minimalist 52-week drawdown SGOV Shield operating state (PRD v1.6)."""

    NORMAL_HOLD = "NORMAL_HOLD"
    REFILL_SHIELD = "REFILL_SHIELD"
    RECOVERY_HOLD = "RECOVERY_HOLD"
    DEPLOY_T1 = "DEPLOY_T1"
    DEPLOY_T2 = "DEPLOY_T2"
    DEPLOY_T3 = "DEPLOY_T3"


class BenchmarkDrawdownSnapshot(BaseModel):
    """All-Time High (ATH) drawdown & FRED HY OAS observation for the benchmark ETF (e.g. VOO)."""

    as_of: datetime
    benchmark_symbol: str = "VOO"
    current_price: Decimal | None = None
    ath_price: Decimal | None = None
    drawdown_ath_pct: Decimal | None = None
    hy_oas_pct: Decimal | None = None
    hy_oas_date: str | None = None
    source: str = "yfinance"
    warnings: list[str] = Field(default_factory=list)


class IndexValuationSnapshot(BaseModel):
    """Display-only broad index TTM P/E & historical percentile snapshot (e.g. Danjuan)."""

    index_code: str
    etf_symbol: str
    name: str
    pe_ttm: Decimal | None = None
    pe_percentile_pct: Decimal | None = None
    pb: Decimal | None = None
    pb_percentile_pct: Decimal | None = None
    as_of_date: str | None = None
    source: str = "danjuan"
    fetch_error: str | None = None

    @property
    def temperature_zone(self) -> str:
        """Return 3-tier temperature label based on PE percentile (<30% / 30-70% / >70%)."""
        if self.pe_percentile_pct is None:
            return "未知"
        if self.pe_percentile_pct < Decimal("30"):
            return "偏低"
        if self.pe_percentile_pct <= Decimal("70"):
            return "适中"
        return "偏高"


class DCARoutingLine(BaseModel):
    """Single ETF allocation line within a monthly DCA routing plan."""

    symbol: str
    target_pct: Decimal
    actual_pct: Decimal
    deficit_pct: Decimal
    allocated_usd: Decimal


class ShieldDeploymentPlan(BaseModel):
    """ATH drawdown SGOV shield plan with target-cap anchoring and HY OAS soft brake."""

    as_of: datetime
    execution_mode: str = "RECOMMEND_ONLY"
    enabled: bool = True
    regime: ShieldRegime
    benchmark: BenchmarkDrawdownSnapshot
    shield_target_pct: Decimal
    shield_actual_pct: Decimal
    operational_floor_pct: Decimal
    shield_value_usd: Decimal
    deployable_shield_usd: Decimal
    target_shield_after_deploy_pct: Decimal | None = None
    recommended_deploy_usd: Decimal = Decimal("0.00")
    credit_risk_warning: bool = False
    credit_risk_message: str = ""
    refill_gate_open: bool = True
    refill_paused: bool = False
    triggered_conditions: list[str] = Field(default_factory=list)
    deployment_lines: list[DCARoutingLine] = Field(default_factory=list)
    headline: str = ""
    notes: list[str] = Field(default_factory=list)

    @property
    def is_actionable_deployment(self) -> bool:
        """Return True when T1/T2/T3 drawdown deployment is active with positive capital."""
        return (
            self.regime
            in {ShieldRegime.DEPLOY_T1, ShieldRegime.DEPLOY_T2, ShieldRegime.DEPLOY_T3}
            and self.recommended_deploy_usd > Decimal("0")
        )


class DCARoutingPlan(BaseModel):
    """Deterministic monthly pure-deficit DCA routing output (PRD v1.6)."""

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
    """Portfolio-wide 5/25 rebalancing and prohibited-asset check."""

    as_of: datetime
    active_preset: str
    net_liquidation_value: Decimal
    needs_rebalance: bool = False
    sleeves: list[RebalanceSleeveCheck] = Field(default_factory=list)
    prohibited_holdings: dict[str, Decimal] = Field(default_factory=dict)
    prohibited_total_pct: Decimal = Decimal("0")
    action_items: list[str] = Field(default_factory=list)
