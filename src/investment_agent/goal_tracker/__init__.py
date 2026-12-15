"""Deterministic 15-year $2M retirement goal trajectory module (PRD v1.5 §2)."""

from investment_agent.goal_tracker.engine import (
    DEFAULT_RETURN_SCENARIOS,
    format_goal_simulation_markdown,
    simulate_retirement_goal,
)
from investment_agent.goal_tracker.models import (
    GoalLeverSensitivity,
    GoalScenarioRow,
    GoalSimulationReport,
    ReturnScenario,
)

__all__ = [
    "DEFAULT_RETURN_SCENARIOS",
    "GoalLeverSensitivity",
    "GoalScenarioRow",
    "GoalSimulationReport",
    "ReturnScenario",
    "format_goal_simulation_markdown",
    "simulate_retirement_goal",
]
