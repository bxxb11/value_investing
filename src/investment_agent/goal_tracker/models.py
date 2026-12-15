"""Pydantic models for the 15-year $2M retirement goal trajectory module (PRD v1.5 §2)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field


class ReturnScenario(BaseModel):
    """Named annual nominal pre-tax return assumption."""

    label: str
    annual_return_pct: Decimal


class GoalScenarioRow(BaseModel):
    """Single row in the initial-capital x annual-return scenario matrix."""

    initial_capital_label: str
    initial_capital_usd: Decimal
    scenario_label: str
    annual_return_pct: Decimal
    projected_value_usd: Decimal
    gap_to_target_usd: Decimal
    required_monthly_contribution_usd: Decimal
    years_to_target: Decimal | None = None
    step_up_projected_value_usd: Decimal


class GoalLeverSensitivity(BaseModel):
    """Three-lever sensitivity row showing impact vs baseline."""

    lever_name: str
    description: str
    baseline_outcome_usd: Decimal
    adjusted_outcome_usd: Decimal
    delta_usd: Decimal


class GoalSimulationReport(BaseModel):
    """Complete deterministic $2M retirement trajectory simulation report."""

    as_of_date: date
    target_usd: Decimal
    horizon_years: int
    monthly_contribution_usd: Decimal
    contribution_step_up_pct: Decimal
    active_initial_capital_usd: Decimal
    active_initial_capital_label: str
    baseline_return_pct: Decimal = Decimal("7.50")
    baseline_projected_value_usd: Decimal
    baseline_gap_to_target_usd: Decimal
    scenarios: list[GoalScenarioRow] = Field(default_factory=list)
    lever_sensitivities: list[GoalLeverSensitivity] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
