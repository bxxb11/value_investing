"""Step A flexible allocation, DCA routing, and 5/25 rebalancing engine (PRD v1.4)."""

from investment_agent.strategy.engine import (
    check_rebalance_5_25,
    evaluate_shield_deployment,
    format_shield_markdown,
    format_strategy_markdown,
    route_monthly_dca,
)
from investment_agent.strategy.models import (
    DCARoutingLine,
    DCARoutingPlan,
    RebalanceReport,
    RebalanceSleeveCheck,
    ShieldDeploymentPlan,
    ShieldRegime,
    SleeveDriftStatus,
)

__all__ = [
    "DCARoutingLine",
    "DCARoutingPlan",
    "RebalanceReport",
    "RebalanceSleeveCheck",
    "ShieldDeploymentPlan",
    "ShieldRegime",
    "SleeveDriftStatus",
    "check_rebalance_5_25",
    "evaluate_shield_deployment",
    "format_shield_markdown",
    "format_strategy_markdown",
    "route_monthly_dca",
]
