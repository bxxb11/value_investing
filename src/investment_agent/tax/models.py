"""Canonical Pydantic models for Robinhood YTD realized sales and tax-saving reports."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field


class HoldingTerm(StrEnum):
    """Holding period tax classification."""

    SHORT_TERM = "short_term"
    LONG_TERM = "long_term"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class CostBasisStatus(StrEnum):
    """FIFO cost-basis matching completeness for a realized sale."""

    MATCHED = "matched"
    PARTIAL = "partial"
    UNMATCHED = "unmatched"
    MISSING_SYMBOL = "missing_symbol"


class TaxActionPriority(StrEnum):
    """Priority tier for actionable tax-saving recommendations."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    INFO = "INFO"


class RealizedSaleRecord(BaseModel):
    """Individual realized sale record evaluated via per-account FIFO lots."""

    tx_date: date
    account_id: str
    account_name: str
    account_type: str
    is_taxable: bool
    symbol: str | None = None
    quantity: Decimal
    sell_price: Decimal | None = None
    gross_proceeds_usd: Decimal
    fees_usd: Decimal = Decimal("0")
    net_proceeds_usd: Decimal
    matched_quantity: Decimal = Decimal("0")
    unmatched_quantity: Decimal = Decimal("0")
    cost_basis_usd: Decimal | None = None
    realized_gain_loss_usd: Decimal | None = None
    short_term_gain_loss_usd: Decimal = Decimal("0")
    long_term_gain_loss_usd: Decimal = Decimal("0")
    holding_term: HoldingTerm = HoldingTerm.UNKNOWN
    weighted_holding_days: int | None = None
    earliest_acquired_date: date | None = None
    basis_status: CostBasisStatus = CostBasisStatus.UNMATCHED
    wash_sale_suspected: bool = False
    wash_sale_ira_permanent: bool = False
    wash_sale_note: str = ""
    broker_tx_id: str | None = None


class SymbolYtdTaxSummary(BaseModel):
    """Per-symbol rollup of YTD taxable Robinhood sales."""

    symbol: str
    sell_count: int
    total_quantity_sold: Decimal
    net_proceeds_usd: Decimal
    matched_cost_basis_usd: Decimal
    short_term_gain_loss_usd: Decimal
    long_term_gain_loss_usd: Decimal
    total_realized_gain_loss_usd: Decimal
    unmatched_proceeds_usd: Decimal
    wash_sale_count: int = 0


class HarvestCandidate(BaseModel):
    """Open taxable losing position prioritized for tax-loss harvesting."""

    account_id: str
    account_name: str
    symbol: str
    is_prohibited: bool = False
    is_core_etf: bool = False
    priority_rank: int
    priority_label: str
    quantity: Decimal
    average_cost: Decimal | None = None
    market_price: Decimal | None = None
    market_value_usd: Decimal
    unrealized_loss_usd: Decimal
    unrealized_loss_pct: Decimal | None = None
    estimated_holding_term: HoldingTerm = HoldingTerm.UNKNOWN
    estimated_tax_saving_usd: Decimal
    wash_sale_risk: bool = False
    wash_sale_risk_reason: str = ""
    cross_broker_held_in_fidelity: bool = False
    cross_rh_held_accounts: list[str] = Field(default_factory=list)
    safe_rebuy_after: date
    suggested_replacement: str = ""


class OptionRealizedRecord(BaseModel):
    """Closed or expired Robinhood option contract realized gain/loss record."""

    contract: str
    underlying: str
    option_type: str = ""
    expiration_date: date | None = None
    strike_price: Decimal | None = None
    account_id: str
    account_name: str
    open_date: date
    close_date: date
    close_reason: str  # "closed" | "expired"
    position_side: str  # "long" | "short"
    quantity: Decimal
    open_premium_usd: Decimal
    close_premium_usd: Decimal
    realized_gain_loss_usd: Decimal
    note: str = ""


class FifoPositionDrift(BaseModel):
    """Detected discrepancy between FIFO remaining shares and current broker snapshot."""

    account_id: str
    account_name: str
    symbol: str
    fifo_qty: Decimal
    snapshot_qty: Decimal
    delta_qty: Decimal
    note: str


class PairedTaxPlan(BaseModel):
    """Integrated plan pairing P1/P2 loss harvesting with tax-free prohibited gain cleanup."""

    summary: str
    prohibited_loss_harvested_usd: Decimal = Decimal("0")
    satellite_loss_harvested_usd: Decimal = Decimal("0")
    total_loss_harvested_usd: Decimal = Decimal("0")
    prohibited_gains_offset_usd: Decimal = Decimal("0")
    ordinary_deduction_usd: Decimal = Decimal("0")
    projected_carryforward_usd: Decimal = Decimal("0")
    net_estimated_tax_saving_usd: Decimal = Decimal("0")
    loss_symbols: list[str] = Field(default_factory=list)
    gain_symbols_unlocked: list[str] = Field(default_factory=list)


class ApproachingLongTermLot(BaseModel):
    """Open taxable gaining lot approaching the >1 year long-term capital gains threshold."""

    account_id: str
    account_name: str
    symbol: str
    acquired_date: date
    becomes_long_term_on: date
    days_remaining: int
    quantity: Decimal
    cost_basis_usd: Decimal
    current_value_usd: Decimal
    unrealized_gain_usd: Decimal
    estimated_rate_savings_usd: Decimal


class TaxSavingAction(BaseModel):
    """Concrete, prioritized tax-saving recommendation."""

    priority: TaxActionPriority
    code: str
    title: str
    impact_usd: Decimal | None = None
    detail: str


class RobinhoodTaxReport(BaseModel):
    """Complete YTD Robinhood sales summary, Schedule D estimate, and tax-saving plan."""

    tax_year: int
    as_of_date: date
    days_left_in_tax_year: int
    last_trading_day_hint: date

    taxable_account_ids: list[str] = Field(default_factory=list)
    taxable_account_names: list[str] = Field(default_factory=list)
    taxable_accounts_with_tx_history: list[str] = Field(default_factory=list)
    taxable_accounts_missing_tx_history: list[str] = Field(default_factory=list)
    roth_ira_sell_count: int = 0
    roth_ira_sell_proceeds_usd: Decimal = Decimal("0")

    ytd_sell_count: int = 0
    ytd_gross_proceeds_usd: Decimal = Decimal("0")
    ytd_fees_usd: Decimal = Decimal("0")
    ytd_net_proceeds_usd: Decimal = Decimal("0")
    ytd_matched_proceeds_usd: Decimal = Decimal("0")
    ytd_unmatched_proceeds_usd: Decimal = Decimal("0")
    basis_coverage_pct: Decimal = Decimal("0")
    ytd_matched_cost_basis_usd: Decimal = Decimal("0")

    stock_net_realized_gain_loss_usd: Decimal = Decimal("0")
    option_closed_count: int = 0
    option_expired_count: int = 0
    option_realized_gain_loss_usd: Decimal = Decimal("0")

    realized_st_gain_loss_usd: Decimal = Decimal("0")
    realized_lt_gain_loss_usd: Decimal = Decimal("0")
    raw_net_realized_gain_loss_usd: Decimal = Decimal("0")
    net_realized_gain_loss_usd: Decimal = Decimal("0")
    gross_realized_gains_usd: Decimal = Decimal("0")
    gross_realized_losses_usd: Decimal = Decimal("0")
    prior_year_loss_carryforward_usd: Decimal = Decimal("0")
    net_taxable_gain_after_carryforward_usd: Decimal = Decimal("0")
    ytd_taxable_dividends_usd: Decimal = Decimal("0")

    wash_sale_count: int = 0
    wash_sale_ira_permanent_count: int = 0
    wash_sale_flagged_loss_usd: Decimal = Decimal("0")
    wash_sale_disallowed_loss_usd: Decimal = Decimal("0")

    short_term_tax_rate_pct: Decimal
    long_term_tax_rate_pct: Decimal
    annual_ordinary_loss_deduction_usd: Decimal
    estimated_tax_owed_usd: Decimal = Decimal("0")
    ordinary_income_deduction_used_usd: Decimal = Decimal("0")
    remaining_3k_deduction_headroom_usd: Decimal = Decimal("0")
    projected_loss_carryforward_next_year_usd: Decimal = Decimal("0")
    loss_harvest_needed_to_break_even_usd: Decimal = Decimal("0")
    loss_harvest_target_for_max_3k_usd: Decimal = Decimal("0")
    tax_free_gain_budget_usd: Decimal = Decimal("0")
    max_potential_tax_saving_usd: Decimal = Decimal("0")

    total_unrealized_gains_usd: Decimal = Decimal("0")
    total_unrealized_losses_usd: Decimal = Decimal("0")
    prohibited_unrealized_losses_usd: Decimal = Decimal("0")
    prohibited_unrealized_gains_usd: Decimal = Decimal("0")

    should_expand_in_email: bool = False
    email_expand_reasons: list[str] = Field(default_factory=list)
    paired_tax_plan: PairedTaxPlan | None = None
    harvest_candidates: list[HarvestCandidate] = Field(default_factory=list)
    approaching_long_term_lots: list[ApproachingLongTermLot] = Field(default_factory=list)
    realized_sales: list[RealizedSaleRecord] = Field(default_factory=list)
    option_realized_records: list[OptionRealizedRecord] = Field(default_factory=list)
    fifo_position_drifts: list[FifoPositionDrift] = Field(default_factory=list)
    symbol_summaries: list[SymbolYtdTaxSummary] = Field(default_factory=list)
    actions: list[TaxSavingAction] = Field(default_factory=list)
    data_warnings: list[str] = Field(default_factory=list)
    has_incomplete_data: bool = False


class TaxSwitchAnalysis(BaseModel):
    """California Taxable after-tax switch hurdle evaluation (PRD v1.8)."""

    sell_symbol: str
    buy_symbol: str
    holding_term: HoldingTerm = HoldingTerm.LONG_TERM
    quantity_to_sell: Decimal
    current_price: Decimal
    cost_basis_per_share: Decimal
    gross_proceeds_usd: Decimal
    cost_basis_usd: Decimal
    unrealized_gain_loss_usd: Decimal
    applicable_tax_rate_pct: Decimal
    long_term_tax_rate_pct: Decimal
    horizon_years: int
    baseline_old_return_pct: Decimal
    expected_annual_alpha_pct: Decimal
    estimated_tax_bill_usd: Decimal
    net_reinvestable_usd: Decimal
    tax_drag_pct: Decimal
    capital_recovery_annual_hurdle_pct: Decimal
    exact_after_tax_breakeven_alpha_pct: Decimal
    hold_terminal_after_tax_usd: Decimal
    switch_terminal_after_tax_usd: Decimal
    net_advantage_usd: Decimal
    verdict: str  # "SWITCH_WORTHWHILE" | "HOLD_TAX_DRAG_TOO_HIGH" | "TLH_BONUS_SWITCH"
    rationale: str
    warnings: list[str] = Field(default_factory=list)

