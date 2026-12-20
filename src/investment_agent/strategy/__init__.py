"""Step A pure-deficit DCA routing, 5/25 rebalancing, and 52W drawdown SGOV shield."""

from investment_agent.strategy.engine import (
    check_rebalance_5_25,
    evaluate_shield_deployment,
    format_shield_markdown,
    format_strategy_markdown,
    route_monthly_dca,
)
from investment_agent.strategy.models import (
    BenchmarkDrawdownSnapshot,
    DCARoutingLine,
    DCARoutingPlan,
    IndexValuationSnapshot,
    RebalanceReport,
    RebalanceSleeveCheck,
    ShieldDeploymentPlan,
    ShieldRegime,
    SleeveDriftStatus,
)

__all__ = [
    "BenchmarkDrawdownSnapshot",
    "DCARoutingLine",
    "DCARoutingPlan",
    "IndexValuationSnapshot",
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
