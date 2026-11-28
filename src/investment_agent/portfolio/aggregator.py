"""Cross-account position aggregation preserving per-account and tax-lot granularity."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from investment_agent.models.domain import (
    AccountBreakdown,
    AggregatedPosition,
    Position,
)


def aggregate_positions(
    positions: list[Position],
    total_portfolio_value: Decimal,
) -> list[AggregatedPosition]:
    """Aggregate holdings by normalized symbol across Fidelity and Robinhood.

    Per-account Position records remain untouched elsewhere so tax lots and account
    tax types are never collapsed.
    """
    grouped: dict[str, list[Position]] = defaultdict(list)
    for pos in positions:
        grouped[pos.symbol].append(pos)

    aggregated: list[AggregatedPosition] = []
    for symbol, items in grouped.items():
        total_qty = Decimal("0")
        total_mv = Decimal("0")
        cost_numerator = Decimal("0")
        cost_qty = Decimal("0")
        total_pnl = Decimal("0")
        has_pnl = False
        latest_price: Decimal | None = None
        breakdowns: list[AccountBreakdown] = []

        for item in items:
            qty = item.quantity or Decimal("0")
            total_qty += qty
            total_mv += item.market_value
            if item.average_cost is not None and qty > Decimal("0"):
                cost_numerator += qty * item.average_cost
                cost_qty += qty
            if item.unrealized_pnl is not None:
                total_pnl += item.unrealized_pnl
                has_pnl = True
            if item.market_price is not None:
                latest_price = item.market_price

            breakdowns.append(
                AccountBreakdown(
                    account_id=item.account_id,
                    broker=item.broker,
                    account_type=item.account_type,
                    quantity=qty,
                    average_cost=item.average_cost,
                    market_value=item.market_value,
                    unrealized_pnl=item.unrealized_pnl,
                )
            )

        weighted_avg_cost = (
            (cost_numerator / cost_qty).quantize(Decimal("0.000001"))
            if cost_qty > Decimal("0")
            else None
        )
        weight_pct = (
            ((total_mv / total_portfolio_value) * Decimal("100")).quantize(Decimal("0.01"))
            if total_portfolio_value > Decimal("0")
            else Decimal("0.00")
        )

        aggregated.append(
            AggregatedPosition(
                symbol=symbol,
                asset_type=items[0].asset_type,
                total_quantity=total_qty,
                weighted_average_cost=weighted_avg_cost,
                market_price=latest_price,
                total_market_value=total_mv.quantize(Decimal("0.0001")),
                total_unrealized_pnl=total_pnl.quantize(Decimal("0.0001")) if has_pnl else None,
                weight_pct=weight_pct,
                account_breakdown=breakdowns,
            )
        )

    aggregated.sort(key=lambda item: item.total_market_value, reverse=True)
    return aggregated
