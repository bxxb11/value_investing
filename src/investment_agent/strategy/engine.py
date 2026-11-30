"""Deterministic Step A DCA routing and 5/25 threshold rebalancing engine."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from investment_agent.config.constitution import (
    AllocationStrategyConfig,
    InvestmentConstitution,
    SleeveRole,
    SleeveTarget,
)
from investment_agent.diagnostics.models import (
    DiagnosticsReport,
    TechnicalRegime,
    TickerDiagnostic,
    ValuationRegime,
)
from investment_agent.models.domain import AssetType, PortfolioSnapshot
from investment_agent.strategy.models import (
    DCARoutingLine,
    DCARoutingPlan,
    RebalanceReport,
    RebalanceSleeveCheck,
    SleeveDriftStatus,
)

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _require_strategy(constitution: InvestmentConstitution) -> AllocationStrategyConfig:
    if constitution.allocation_strategy is None:
        raise ValueError(
            "allocation_strategy is not configured in investment_constitution.yaml."
        )
    return constitution.allocation_strategy


def _compute_sleeve_actuals(
    snapshot: PortfolioSnapshot,
    strategy: AllocationStrategyConfig,
) -> tuple[
    dict[str, SleeveTarget],
    dict[str, Decimal],
    dict[str, dict[str, Decimal]],
    dict[str, Decimal],
]:
    """Map portfolio holdings + cash into strategic sleeves, returning actual % and breakdowns."""
    sleeves = strategy.resolved_sleeves()
    prohibited_set = strategy.prohibited_set()

    proxy_to_sleeve: dict[str, str] = {}
    for s_name, s_cfg in sleeves.items():
        proxy_to_sleeve[s_name] = s_name
        for proxy in s_cfg.proxy_symbols:
            proxy_to_sleeve[proxy.upper()] = s_name

    actual_pct: dict[str, Decimal] = {k: _ZERO for k in sleeves}
    breakdowns: dict[str, dict[str, Decimal]] = {k: {} for k in sleeves}
    prohibited_holdings: dict[str, Decimal] = {}

    nlv = snapshot.net_liquidation_value
    cash_pct = _q2((snapshot.total_cash / nlv) * _HUNDRED) if nlv > _ZERO else _ZERO
    if cash_pct > _ZERO and "CASH" in proxy_to_sleeve:
        target_s = proxy_to_sleeve["CASH"]
        actual_pct[target_s] += cash_pct
        breakdowns[target_s]["CASH"] = breakdowns[target_s].get("CASH", _ZERO) + cash_pct

    for agg in snapshot.aggregated_positions:
        sym = agg.symbol.upper()
        wt = agg.weight_pct
        if sym in prohibited_set:
            prohibited_holdings[sym] = wt
            continue
        if sym in proxy_to_sleeve:
            target_s = proxy_to_sleeve[sym]
            actual_pct[target_s] += wt
            breakdowns[target_s][sym] = breakdowns[target_s].get(sym, _ZERO) + wt
        elif agg.asset_type == AssetType.EQUITY and "SATELLITE" in sleeves:
            actual_pct["SATELLITE"] += wt
            breakdowns["SATELLITE"][sym] = breakdowns["SATELLITE"].get(sym, _ZERO) + wt
        elif "SATELLITE" in sleeves:
            # Non-core unclassified ETFs also count against Satellite/non-core budget
            actual_pct["SATELLITE"] += wt
            breakdowns["SATELLITE"][sym] = breakdowns["SATELLITE"].get(sym, _ZERO) + wt

    return sleeves, {k: _q2(v) for k, v in actual_pct.items()}, breakdowns, prohibited_holdings


def _regime_multiplier(diag: TickerDiagnostic | None) -> tuple[Decimal, str]:
    if diag is None:
        return Decimal("1.00"), "Neutral (1.00x)"
    val_r = diag.valuation.valuation_regime
    tech_r = diag.technicals.technical_regime
    if val_r == ValuationRegime.UNDERVALUED or tech_r == TechnicalRegime.OVERSOLD:
        return Decimal("1.25"), f"{val_r.value}/{tech_r.value} (1.25x)"
    if val_r == ValuationRegime.OVERVALUED and tech_r in {
        TechnicalRegime.OVERBOUGHT,
        TechnicalRegime.STRONG,
    }:
        return Decimal("0.75"), f"{val_r.value}/{tech_r.value} (0.75x)"
    return Decimal("1.00"), f"{val_r.value}/{tech_r.value} (1.00x)"


def route_monthly_dca(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    *,
    amount_usd: Decimal | None = None,
    diagnostics: DiagnosticsReport | None = None,
) -> DCARoutingPlan:
    """Route monthly DCA cash strictly to underweight Core ETF sleeves (PRD v1.4 §5.1)."""
    strategy = _require_strategy(constitution)
    total_amt = amount_usd
    if total_amt is None:
        total_amt = constitution.get_parameter_decimal("dca_amount_usd") or Decimal("1300")
    if total_amt <= _ZERO:
        return DCARoutingPlan(
            as_of=snapshot.as_of,
            active_preset=strategy.active_preset,
            total_amount_usd=_ZERO,
            notes=["DCA amount is $0; no routing generated."],
        )

    sleeves, actual_pct, _, _ = _compute_sleeve_actuals(snapshot, strategy)
    diag_map: dict[str, TickerDiagnostic] = (
        {d.symbol.upper(): d for d in diagnostics.diagnostics} if diagnostics else {}
    )

    notes: list[str] = []
    remaining = total_amt
    allocations: dict[str, Decimal] = {}
    cash_floor_triggered = False

    # 1. IPS Cash Floor Guardrail: if shield/cash < investable_cash_min_pct, route to SGOV first
    cash_min = constitution.get_parameter_decimal("investable_cash_min_pct") or Decimal("5")
    shield_keys = [k for k, s in sleeves.items() if s.role == SleeveRole.SHIELD]
    shield_actual = sum((actual_pct.get(k, _ZERO) for k in shield_keys), _ZERO)
    if shield_actual < cash_min and snapshot.net_liquidation_value > _ZERO and shield_keys:
        cash_floor_triggered = True
        shortfall_usd = _q2(
            ((cash_min - shield_actual) / _HUNDRED) * snapshot.net_liquidation_value
        )
        route_to_shield = min(remaining, shortfall_usd)
        if route_to_shield > _ZERO:
            primary_shield = "SGOV" if "SGOV" in sleeves else shield_keys[0]
            allocations[primary_shield] = route_to_shield
            remaining -= route_to_shield
            notes.append(
                f"Cash/Shield actual {shield_actual}% < IPS floor {cash_min}%; "
                f"prioritized ${route_to_shield} to {primary_shield}."
            )

    # 2. Route remaining DCA strictly to dca_eligible sleeves (Core ETFs; never Satellite)
    eligible = [
        (k, s)
        for k, s in sleeves.items()
        if s.dca_eligible and s.role != SleeveRole.SATELLITE and s.target_pct > _ZERO
    ]
    if remaining > _ZERO and eligible:
        scores: dict[str, Decimal] = {}
        mults: dict[str, tuple[Decimal, str]] = {}
        for k, s in eligible:
            mult, m_note = _regime_multiplier(diag_map.get(k))
            mults[k] = (mult, m_note)
            deficit = max(_ZERO, s.target_pct - actual_pct.get(k, _ZERO))
            if deficit > _ZERO:
                scores[k] = deficit * mult

        if not scores:
            notes.append("All Core ETF sleeves are at/above target; routing by target weights.")
            for k, s in eligible:
                mult, _ = mults[k]
                scores[k] = s.target_pct * mult

        total_score = sum(scores.values(), _ZERO)
        raw_allocs: dict[str, Decimal] = {}
        for k, sc in scores.items():
            raw_allocs[k] = _q2((remaining * sc) / total_score)

        # Consolidate tickets below min_dca_ticket_usd into highest-score sleeve
        min_ticket = strategy.min_dca_ticket_usd
        top_sym = max(scores, key=lambda sym: scores[sym])
        small_sum = _ZERO
        for k in list(raw_allocs.keys()):
            if k != top_sym and raw_allocs[k] < min_ticket:
                small_sum += raw_allocs.pop(k)
        raw_allocs[top_sym] = raw_allocs.get(top_sym, _ZERO) + small_sum

        # Fix rounding penny drift on top_sym
        allocated_sum = sum(raw_allocs.values(), _ZERO)
        raw_allocs[top_sym] += remaining - allocated_sum

        for k, amt in raw_allocs.items():
            if amt > _ZERO:
                allocations[k] = allocations.get(k, _ZERO) + amt

    lines: list[DCARoutingLine] = []
    for k, amt in sorted(allocations.items(), key=lambda kv: kv[1], reverse=True):
        s_cfg = sleeves[k]
        act = actual_pct.get(k, _ZERO)
        deficit = _q2(max(_ZERO, s_cfg.target_pct - act))
        mult, m_note = _regime_multiplier(diag_map.get(k))
        lines.append(
            DCARoutingLine(
                symbol=k,
                target_pct=s_cfg.target_pct,
                actual_pct=act,
                deficit_pct=deficit,
                regime_multiplier=mult,
                regime_note=m_note,
                allocated_usd=amt,
            )
        )

    return DCARoutingPlan(
        as_of=snapshot.as_of,
        active_preset=strategy.active_preset,
        total_amount_usd=total_amt,
        cash_floor_priority_triggered=cash_floor_triggered,
        lines=lines,
        notes=notes,
    )


def check_rebalance_5_25(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
) -> RebalanceReport:
    """Evaluate portfolio drift against 5/25 threshold bands and prohibited-asset policy."""
    strategy = _require_strategy(constitution)
    sleeves, actual_pct, breakdowns, prohibited = _compute_sleeve_actuals(snapshot, strategy)

    checks: list[RebalanceSleeveCheck] = []
    action_items: list[str] = []
    needs_rebalance = False

    abs_band = strategy.rebalance_abs_band_pct
    rel_frac = strategy.rebalance_rel_band_pct / _HUNDRED

    for k, s_cfg in sleeves.items():
        tgt = s_cfg.target_pct
        act = actual_pct.get(k, _ZERO)
        drift = _q2(act - tgt)
        band = _q2(min(abs_band, tgt * rel_frac)) if tgt > _ZERO else abs_band
        lower = _q2(max(_ZERO, tgt - band))
        upper = _q2(min(_HUNDRED, tgt + band))

        if act < lower:
            status = SleeveDriftStatus.UNDERWEIGHT_BREACH
            needs_rebalance = True
            action_items.append(
                f"UNDERWEIGHT {k} ({act}% vs {tgt}%, floor {lower}%): "
                "prioritize via monthly DCA + DRIP cash redirection."
            )
        elif act > upper:
            status = SleeveDriftStatus.OVERWEIGHT_BREACH
            needs_rebalance = True
            if s_cfg.role == SleeveRole.SATELLITE:
                action_items.append(
                    f"OVERWEIGHT {k} ({act}% vs cap {tgt}%): freeze satellite buys and "
                    "evaluate tax-lot trim / dilution via Core ETF DCA."
                )
            else:
                action_items.append(
                    f"OVERWEIGHT {k} ({act}% vs {tgt}%, cap {upper}%): halt DCA to {k}; "
                    "rebalance in Roth IRA first or harvest losses if taxable."
                )
        else:
            status = SleeveDriftStatus.ON_TARGET

        checks.append(
            RebalanceSleeveCheck(
                sleeve=k,
                role=s_cfg.role.value,
                target_pct=tgt,
                actual_pct=act,
                drift_pct=drift,
                tolerance_band_pct=band,
                lower_bound_pct=lower,
                upper_bound_pct=upper,
                status=status,
                proxy_breakdown=breakdowns.get(k, {}),
            )
        )

    prohibited_total = _q2(sum(prohibited.values(), _ZERO))
    if prohibited:
        needs_rebalance = True
        syms = ", ".join(f"{s}({w}%)" for s, w in sorted(prohibited.items(), key=lambda x: -x[1]))
        action_items.insert(
            0,
            f"PROHIBITED ASSETS ({prohibited_total}% total): {syms} — "
            "zero-allocation policy; evaluate tax-aware exit into Core ETFs.",
        )

    return RebalanceReport(
        as_of=snapshot.as_of,
        active_preset=strategy.active_preset,
        net_liquidation_value=snapshot.net_liquidation_value,
        needs_rebalance=needs_rebalance,
        sleeves=checks,
        prohibited_holdings=prohibited,
        prohibited_total_pct=prohibited_total,
        action_items=action_items,
    )


def format_strategy_markdown(
    dca_plan: DCARoutingPlan,
    rebalance: RebalanceReport,
) -> str:
    """Render Step A DCA routing and 5/25 rebalance check as clean markdown."""
    lines: list[str] = [
        f"## Step A 策略执行与再平衡看板 (Preset: `{dca_plan.active_preset}`)",
        "",
        f"### 1. 本期 DCA 资金路由 (${dca_plan.total_amount_usd})",
        "| 标的桶 | 目标权重 | 当前权重 | 欠配缺口 | 估值/技术乘数 | 本期建议买入 |",
        "| :--- | ---: | ---: | ---: | :---: | ---: |",
    ]
    for ln in dca_plan.lines:
        lines.append(
            f"| {ln.symbol} | {ln.target_pct}% | {ln.actual_pct}% | "
            f"{ln.deficit_pct}% | {ln.regime_note} | **${ln.allocated_usd}** |"
        )
    if dca_plan.notes:
        lines.append("")
        for n in dca_plan.notes:
            lines.append(f"- {n}")

    lines.extend(
        [
            "",
            "### 2. 5/25 阈值再平衡与红线检查",
            "| 资产桶 | 角色 | 目标 | 当前 | 容忍区间 | 偏离 | 状态 |",
            "| :--- | :--- | ---: | ---: | :---: | ---: | :--- |",
        ]
    )
    for s in rebalance.sleeves:
        lines.append(
            f"| {s.sleeve} | {s.role} | {s.target_pct}% | {s.actual_pct}% | "
            f"{s.lower_bound_pct}%–{s.upper_bound_pct}% | {s.drift_pct:+}% | {s.status.value} |"
        )
    if rebalance.action_items:
        lines.append("")
        lines.append("**优先执行建议（税务最优顺位）：**")
        for item in rebalance.action_items:
            lines.append(f"- {item}")

    return "\n".join(lines)
