"""Non-judgmental Pre-Trade Challenge generator per PRD §4.3."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field

from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.models.domain import PortfolioSnapshot
from investment_agent.pdi.models import ThesisRecord, ValuationAnchor


class PreTradeChallenge(BaseModel):
    """Structured reflection prompt triggered before buy/sell/DCA changes."""

    symbol: str
    proposed_action: str
    current_weight_pct: Decimal = Decimal("0.00")
    valuation_summary: str
    ips_alignment_notes: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    feynman_check: list[str] = Field(default_factory=list)


def generate_pre_trade_challenge(
    *,
    symbol: str,
    proposed_action: str,
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    valuation: ValuationAnchor | None = None,
    thesis: ThesisRecord | None = None,
) -> PreTradeChallenge:
    """Build the 5 PRD §4.3 Pre-Trade Challenge checks plus PRD v1.5 Feynman Check."""
    sym = symbol.strip().upper()
    current_weight = Decimal("0.00")
    current_price = None
    for agg in snapshot.aggregated_positions:
        if agg.symbol.upper() == sym:
            current_weight = agg.weight_pct
            current_price = agg.market_price
            break

    if valuation is not None:
        val_summary = (
            f"Current price={current_price or 'N/A'} | Bear=${valuation.bear_value}, "
            f"Base=${valuation.base_value}, Bull=${valuation.bull_value}"
        )
    else:
        val_summary = f"Current price={current_price or 'N/A'} | No Bear/Base/Bull anchor recorded."

    ips_notes: list[str] = [
        (
            f"Execution mode: {constitution.execution_mode} "
            "(recommend-only; manual execution required)."
        ),
        f"Monthly DCA plan: ${constitution.get_parameter_decimal('dca_amount_usd')} "
        f"({constitution.parameters['dca_frequency'].value}).",
    ]
    stock_cap = constitution.get_parameter_decimal("max_single_stock_pct")
    if stock_cap is not None:
        ips_notes.append(
            f"Current {sym} weight: {current_weight}% (single-stock cap: {stock_cap}%)."
        )

    if thesis and thesis.kill_criteria:
        ips_notes.append("Active kill criteria: " + "; ".join(thesis.kill_criteria))

    questions = [
        (
            "1. Emotion check: Is this trade driven by recent price swings/FOMO/panic, "
            "or by your IPS?"
        ),
        (
            "2. Fundamental evidence: What new filing, earnings, or moat evidence changed "
            "since your last review?"
        ),
        (
            f"3. Zero-base test: If you held 0% of {sym} in cash today, would you initiate "
            "this position at this price?"
        ),
        (
            "4. IPS & risk budget: Does this fit within your cash reserve floor, "
            "concentration limits, and DCA plan?"
        ),
        (
            "5. Adverse-move plan: If the price moves 10% against you immediately after "
            "execution, what is your pre-committed response?"
        ),
    ]

    feynman_check = [
        (
            f"费曼自述关 A（商业模式）：用你自己的大白话写清 {sym} 到底靠什么赚钱、客户为何持续付钱"
            "（严禁直接复制 AI 研报摘要）。"
        ),
        (
            "费曼自述关 B（一票否决条件）：写下 3 条触发即卖出的量化 Kill Criteria，"
            "并在建仓后跨 2 个财报季追踪假设兑现度。"
        ),
    ]

    return PreTradeChallenge(
        symbol=sym,
        proposed_action=proposed_action,
        current_weight_pct=current_weight,
        valuation_summary=val_summary,
        ips_alignment_notes=ips_notes,
        questions=questions,
        feynman_check=feynman_check,
    )
