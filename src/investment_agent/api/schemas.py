"""Pydantic request/response schemas for the Phase 2 REST API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from investment_agent.analytics.metrics import IPSConstraintCheck
from investment_agent.decisions.journal import DecisionLog, DecisionState
from investment_agent.models.domain import DataQualityStatus, PortfolioSnapshot
from investment_agent.pdi.models import PDIRunResult
from investment_agent.strategy.models import (
    DCARoutingPlan,
    RebalanceReport,
    ShieldDeploymentPlan,
)

DataSourceMode = Literal["auto", "supabase", "csv"]
DecisionSourceMode = Literal["auto", "supabase", "local"]


class HealthResponse(BaseModel):
    """Service liveness and governance posture."""

    status: str = "ok"
    execution_mode: str = "RECOMMEND_ONLY"
    constitution_version: str
    supabase_configured: bool
    active_brokers: list[str] = Field(default_factory=list)


class SnapshotHistoryPoint(BaseModel):
    """Single chronological point for historical NLV / cash / drawdown curves."""

    as_of: datetime
    net_liquidation_value: Decimal
    invested_value: Decimal
    total_cash: Decimal
    net_external_contributions: Decimal = Decimal("0")
    dq_status: DataQualityStatus = DataQualityStatus.PASSED


class PortfolioAnalyticsSummary(BaseModel):
    """Deterministic return and drawdown summary metrics."""

    xirr_pct: Decimal | None = None
    twr_pct: Decimal | None = None
    cagr_pct: Decimal | None = None
    drawdown_pct: Decimal = Decimal("0.00")
    peak_nlv: Decimal = Decimal("0.00")


class PortfolioOverviewResponse(BaseModel):
    """Full portfolio overview payload for Dashboard Tab 1 and API clients."""

    data_source: str
    active_brokers: list[str] = Field(default_factory=list)
    snapshot: PortfolioSnapshot
    ips_check: IPSConstraintCheck
    rebalance: RebalanceReport | None = None
    analytics: PortfolioAnalyticsSummary
    history: list[SnapshotHistoryPoint] = Field(default_factory=list)


class MacroStrategyResponse(BaseModel):
    """Macro Tri-Factor SGOV Shield, monthly DCA routing, and 5/25 rebalance payload."""

    data_source: str
    as_of: datetime
    dca_plan: DCARoutingPlan
    rebalance: RebalanceReport
    shield_plan: ShieldDeploymentPlan


class PDIResponse(BaseModel):
    """P0-P4 Portfolio Decision Intelligence recommendations payload."""

    data_source: str
    as_of: datetime
    dq_status: DataQualityStatus
    pdi_result: PDIRunResult


class PreTradeChallengeRequest(BaseModel):
    """Request body for generating the 5-question Pre-Trade Challenge."""

    symbol: str = Field(..., min_length=1, max_length=20)
    proposed_action: str = Field(..., min_length=1, max_length=120)
    source: DataSourceMode = "auto"
    offline: bool = False


class DecisionCreateRequest(BaseModel):
    """Request body for recording a three-state user decision."""

    symbol: str = Field(..., min_length=1, max_length=20)
    decision_state: DecisionState
    recommended_action: str = ""
    executed_price: Decimal | None = None
    executed_quantity: Decimal | None = None
    reminder_condition: str | None = None
    rejection_reason: str | None = None
    pre_trade_challenge_notes: str = ""


class DecisionCreateResponse(BaseModel):
    """Response confirming persistence of a three-state decision."""

    entry: DecisionLog
    persisted_to: list[str] = Field(default_factory=list)


class DecisionListResponse(BaseModel):
    """Response containing decision journal entries."""

    source: str
    entries: list[DecisionLog] = Field(default_factory=list)


class RobinhoodSyncRequest(BaseModel):
    """Request body for triggering a read-only Robinhood portfolio sync."""

    live_prices: bool = True
    save_supabase: bool | None = None


class RobinhoodSyncResponse(BaseModel):
    """Summary returned after syncing read-only Robinhood holdings and cash."""

    source: str
    as_of: datetime
    accounts: list[str] = Field(default_factory=list)
    net_liquidation_value: Decimal
    invested_value: Decimal
    total_cash: Decimal
    positions_count: int
    transactions_parsed: int
    transactions_inserted: int
    dq_status: DataQualityStatus
    saved_to_supabase: bool
    snapshot_id: int | None = None

