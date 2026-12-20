"""Step A pure-deficit DCA, 5/25 rebalancing, and 52W drawdown shield (PRD v1.6)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from investment_agent.config.constitution import (
    AllocationStrategyConfig,
    InvestmentConstitution,
    SleeveRole,
    SleeveTarget,
)
from investment_agent.models.domain import PortfolioSnapshot
from investment_agent.strategy.models import (
    BenchmarkDrawdownSnapshot,
    DCARoutingLine,
    DCARoutingPlan,
    RebalanceReport,
    RebalanceSleeveCheck,
    ShieldDeploymentPlan,
    ShieldRegime,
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
        elif "SATELLITE" in sleeves:
            actual_pct["SATELLITE"] += wt
            breakdowns["SATELLITE"][sym] = breakdowns["SATELLITE"].get(sym, _ZERO) + wt

    return sleeves, {k: _q2(v) for k, v in actual_pct.items()}, breakdowns, prohibited_holdings


def _route_amount_to_core_etfs(
    amount_usd: Decimal,
    *,
    sleeves: dict[str, SleeveTarget],
    actual_pct: dict[str, Decimal],
    min_ticket: Decimal,
    notes: list[str],
) -> dict[str, Decimal]:
    """Deterministically route a USD amount strictly by underweight deficit to Core ETFs."""
    eligible = [
        (k, s)
        for k, s in sleeves.items()
        if s.dca_eligible and s.role != SleeveRole.SATELLITE and s.target_pct > _ZERO
    ]
    if amount_usd <= _ZERO or not eligible:
        return {}

    scores: dict[str, Decimal] = {}
    for k, s in eligible:
        deficit = max(_ZERO, s.target_pct - actual_pct.get(k, _ZERO))
        if deficit > _ZERO:
            scores[k] = deficit

    if not scores:
        notes.append("All Core ETF sleeves are at/above target; routing by target weights.")
        for k, s in eligible:
            scores[k] = s.target_pct

    total_score = sum(scores.values(), _ZERO)
    if total_score <= _ZERO:
        return {}

    raw_allocs: dict[str, Decimal] = {
        k: _q2(amount_usd * (sc / total_score)) for k, sc in scores.items()
    }

    if min_ticket > _ZERO and len(raw_allocs) > 1:
        kept = {k: v for k, v in raw_allocs.items() if v >= min_ticket}
        if not kept:
            top_k = max(scores.items(), key=lambda item: item[1])[0]
            kept = {top_k: amount_usd}
        elif len(kept) < len(raw_allocs):
            dropped = [k for k in raw_allocs if k not in kept]
            notes.append(
                f"Consolidated sub-minimum tickets (<${min_ticket}) from {', '.join(dropped)} "
                "into top underweight Core ETFs."
            )
            kept_score = sum((scores[k] for k in kept), _ZERO)
            kept = {k: _q2(amount_usd * (scores[k] / kept_score)) for k in kept}
        raw_allocs = kept

    diff = amount_usd - sum(raw_allocs.values(), _ZERO)
    if diff != _ZERO and raw_allocs:
        top_k = max(raw_allocs.items(), key=lambda item: item[1])[0]
        raw_allocs[top_k] = _q2(raw_allocs[top_k] + diff)

    return raw_allocs


def _build_routing_lines(
    allocations: dict[str, Decimal],
    *,
    sleeves: dict[str, SleeveTarget],
    actual_pct: dict[str, Decimal],
) -> list[DCARoutingLine]:
    lines: list[DCARoutingLine] = []
    for k, amt in sorted(allocations.items(), key=lambda item: -item[1]):
        if amt <= _ZERO:
            continue
        tgt = sleeves[k].target_pct if k in sleeves else _ZERO
        act = actual_pct.get(k, _ZERO)
        lines.append(
            DCARoutingLine(
                symbol=k,
                target_pct=tgt,
                actual_pct=act,
                deficit_pct=_q2(max(_ZERO, tgt - act)),
                allocated_usd=amt,
            )
        )
    return lines


def evaluate_shield_deployment(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    benchmark: BenchmarkDrawdownSnapshot,
) -> ShieldDeploymentPlan:
    """Evaluate minimalist 52-week drawdown SGOV shield ladder (-15% / -20% / -25%)."""
    strategy = _require_strategy(constitution)
    cfg = strategy.shield_deployment
    sleeves, actual_pct, _, _ = _compute_sleeve_actuals(snapshot, strategy)

    shield_sleeves = [k for k, s in sleeves.items() if s.role == SleeveRole.SHIELD]
    shield_target_pct = _q2(sum((sleeves[k].target_pct for k in shield_sleeves), _ZERO))
    shield_actual_pct = _q2(sum((actual_pct.get(k, _ZERO) for k in shield_sleeves), _ZERO))
    op_floor_pct = _q2(cfg.min_operational_floor_pct)

    nlv = snapshot.net_liquidation_value
    shield_value_usd = _q2(nlv * (shield_actual_pct / _HUNDRED)) if nlv > _ZERO else _ZERO
    deployable_pct = max(_ZERO, shield_actual_pct - op_floor_pct)
    deployable_usd = _q2(nlv * (deployable_pct / _HUNDRED)) if nlv > _ZERO else _ZERO

    if not cfg.enabled:
        return ShieldDeploymentPlan(
            as_of=snapshot.as_of,
            enabled=False,
            regime=ShieldRegime.NORMAL_HOLD,
            benchmark=benchmark,
            shield_target_pct=shield_target_pct,
            shield_actual_pct=shield_actual_pct,
            operational_floor_pct=op_floor_pct,
            shield_value_usd=shield_value_usd,
            deployable_shield_usd=deployable_usd,
            headline="SGOV 安全垫自动部署已关闭（仅静态持盾）。",
        )

    dd = benchmark.drawdown_ath_pct
    triggered: list[str] = []
    notes: list[str] = list(benchmark.warnings)

    credit_risk_warning = False
    credit_risk_message = ""
    if benchmark.hy_oas_pct is not None and benchmark.hy_oas_pct >= cfg.hy_oas_warning_pct:
        credit_risk_warning = True
        dt_suffix = f"（{benchmark.hy_oas_date}）" if benchmark.hy_oas_date else ""
        credit_risk_message = (
            f"⚠️ 信用风险软刹车提示：美国高收益债利差 HY OAS 达 {benchmark.hy_oas_pct}%{dt_suffix}"
            f"（≥ {cfg.hy_oas_warning_pct}% 警戒线），可能处于系统性信用收紧或盈利下修期。"
            "保留阶梯测算供人工复核，建议放慢抄底节奏或分批确认；基础月度定投照常推进。"
        )
        notes.append(credit_risk_message)

    regime = ShieldRegime.NORMAL_HOLD
    tier_target_pct: Decimal | None = None

    if dd is not None and dd <= cfg.t3_drawdown_pct:
        regime = ShieldRegime.DEPLOY_T3
        tier_target_pct = _q2(max(cfg.t3_target_shield_pct, op_floor_pct))
        triggered.append(
            f"{benchmark.benchmark_symbol} 距历史高点(ATH)回撤 {dd}% <= {cfg.t3_drawdown_pct}% "
            f"(T3 深度危机档 → SGOV 目标水位 {tier_target_pct}%)"
        )
    elif dd is not None and dd <= cfg.t2_drawdown_pct:
        regime = ShieldRegime.DEPLOY_T2
        tier_target_pct = _q2(max(cfg.t2_target_shield_pct, op_floor_pct))
        triggered.append(
            f"{benchmark.benchmark_symbol} 距历史高点(ATH)回撤 {dd}% <= {cfg.t2_drawdown_pct}% "
            f"(T2 中度回撤档 → SGOV 目标水位 {tier_target_pct}%)"
        )
    elif dd is not None and dd <= cfg.t1_drawdown_pct:
        regime = ShieldRegime.DEPLOY_T1
        tier_target_pct = _q2(max(cfg.t1_target_shield_pct, op_floor_pct))
        triggered.append(
            f"{benchmark.benchmark_symbol} 距历史高点(ATH)回撤 {dd}% <= {cfg.t1_drawdown_pct}% "
            f"(T1 阶梯抄底档 → SGOV 目标水位 {tier_target_pct}%)"
        )

    refill_gate_open = True
    refill_paused = False
    if regime == ShieldRegime.NORMAL_HOLD:
        if shield_actual_pct < shield_target_pct:
            if dd is not None and dd < cfg.refill_drawdown_min_pct:
                regime = ShieldRegime.RECOVERY_HOLD
                refill_gate_open = False
                refill_paused = True
                notes.append(
                    f"暂缓回补 SGOV：{benchmark.benchmark_symbol} 距 ATH 回撤 {dd}% "
                    f"仍深于 {cfg.refill_drawdown_min_pct}%，月度定投继续买入低配 Core ETF。"
                )
            else:
                regime = ShieldRegime.REFILL_SHIELD
                notes.append(
                    f"SGOV 安全垫低于目标 ({shield_actual_pct}% < {shield_target_pct}%)，"
                    "市场已回归常态，月度定投优先回补安全垫。"
                )
        else:
            notes.append(
                f"常态巡航：{benchmark.benchmark_symbol} 距 ATH 回撤 {_fmt_opt(dd, '%')} "
                f"未触及 {cfg.t1_drawdown_pct}% 抄底线，SGOV 维持 {shield_actual_pct}% 吃息待命。"
            )

    recommended_deploy_usd = _ZERO
    deployment_lines: list[DCARoutingLine] = []
    if regime in {ShieldRegime.DEPLOY_T1, ShieldRegime.DEPLOY_T2, ShieldRegime.DEPLOY_T3}:
        assert tier_target_pct is not None
        deploy_pct = max(_ZERO, shield_actual_pct - tier_target_pct)
        if deploy_pct <= _ZERO or nlv <= _ZERO:
            notes.append(
                f"当前 SGOV 水位 ({shield_actual_pct}%) 已达或低于 {regime.value} "
                f"目标水位 ({tier_target_pct}%)，本档已执行完毕，无需重复释放。"
            )
        else:
            recommended_deploy_usd = _q2(nlv * (deploy_pct / _HUNDRED))
            allocs = _route_amount_to_core_etfs(
                recommended_deploy_usd,
                sleeves=sleeves,
                actual_pct=actual_pct,
                min_ticket=strategy.min_dca_ticket_usd,
                notes=notes,
            )
            deployment_lines = _build_routing_lines(
                allocs, sleeves=sleeves, actual_pct=actual_pct
            )
            notes.append(
                f"目标水位锚定：将 SGOV 由 {shield_actual_pct}% 降至 {tier_target_pct}%"
                f"（严守 {op_floor_pct}% 底线）；仅路由至欠配核心 ETF，禁止买入卫星个股。"
            )

    if regime in {ShieldRegime.DEPLOY_T1, ShieldRegime.DEPLOY_T2, ShieldRegime.DEPLOY_T3}:
        assert tier_target_pct is not None
        tier_icon = (
            "🔴 T3 深度危机档"
            if regime == ShieldRegime.DEPLOY_T3
            else ("🟠 T2 回撤档" if regime == ShieldRegime.DEPLOY_T2 else "🟡 T1 阶梯抄底档")
        )
        if recommended_deploy_usd > _ZERO:
            headline = (
                f"{tier_icon}触发（{benchmark.benchmark_symbol} 距 ATH 回撤 {dd}%）："
                f"建议将 SGOV 降至 {tier_target_pct}%"
                f"（释放 ${recommended_deploy_usd} 加仓核心 ETF）"
            )
        else:
            headline = (
                f"{tier_icon}已达标待命（{benchmark.benchmark_symbol} 距 ATH 回撤 {dd}%）："
                f"SGOV {shield_actual_pct}% ≤ 目标水位 {tier_target_pct}%，本档无需重复开火"
            )
    elif regime == ShieldRegime.REFILL_SHIELD:
        headline = (
            f"🛡️ 回补安全垫模式（当前 {shield_actual_pct}% / 目标 {shield_target_pct}%）："
            "月度定投优先补齐 SGOV"
        )
    elif regime == ShieldRegime.RECOVERY_HOLD:
        headline = (
            f"⏳ 震荡修复观望（{benchmark.benchmark_symbol} 距 ATH 回撤 {dd}%）："
            "暂缓回补 SGOV，月度定投继续买入核心 ETF"
        )
    else:
        headline = (
            f"🟢 常态持盾（SGOV {shield_actual_pct}% / 目标 {shield_target_pct}%，"
            f"{benchmark.benchmark_symbol} 距 ATH 回撤 {_fmt_opt(dd, '%')}）"
        )

    return ShieldDeploymentPlan(
        as_of=snapshot.as_of,
        enabled=True,
        regime=regime,
        benchmark=benchmark,
        shield_target_pct=shield_target_pct,
        shield_actual_pct=shield_actual_pct,
        operational_floor_pct=op_floor_pct,
        shield_value_usd=shield_value_usd,
        deployable_shield_usd=deployable_usd,
        target_shield_after_deploy_pct=tier_target_pct,
        recommended_deploy_usd=recommended_deploy_usd,
        credit_risk_warning=credit_risk_warning,
        credit_risk_message=credit_risk_message,
        refill_gate_open=refill_gate_open,
        refill_paused=refill_paused,
        triggered_conditions=triggered,
        deployment_lines=deployment_lines,
        headline=headline,
        notes=notes,
    )


def route_monthly_dca(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    *,
    amount_usd: Decimal | None = None,
    benchmark: BenchmarkDrawdownSnapshot | None = None,
    shield_plan: ShieldDeploymentPlan | None = None,
) -> DCARoutingPlan:
    """Deterministically route monthly DCA strictly by Core ETF underweight deficit (PRD v1.6)."""
    strategy = _require_strategy(constitution)
    total_amt = amount_usd
    if total_amt is None:
        total_amt = constitution.get_parameter_decimal("dca_amount_usd") or Decimal("1300")
    total_amt = _q2(total_amt)

    sleeves, actual_pct, _, _ = _compute_sleeve_actuals(snapshot, strategy)
    notes: list[str] = []

    effective_shield = shield_plan
    if effective_shield is None and benchmark is not None:
        effective_shield = evaluate_shield_deployment(snapshot, constitution, benchmark)

    remaining = total_amt
    allocations: dict[str, Decimal] = {}
    cash_floor_triggered = False

    cash_min_pct = constitution.get_parameter_decimal("investable_cash_min_pct") or Decimal("5")
    shield_sleeves = [k for k, s in sleeves.items() if s.role == SleeveRole.SHIELD]
    shield_actual = sum((actual_pct.get(k, _ZERO) for k in shield_sleeves), _ZERO)
    shield_target = sum((sleeves[k].target_pct for k in shield_sleeves), _ZERO)
    primary_shield = (
        "SGOV" if "SGOV" in sleeves else (shield_sleeves[0] if shield_sleeves else None)
    )

    should_refill = False
    if effective_shield is not None:
        should_refill = effective_shield.regime == ShieldRegime.REFILL_SHIELD
        if effective_shield.refill_paused:
            notes.append("回补暂缓期：月度定投继续 100% 路由至欠配核心 ETF。")
    elif shield_actual < cash_min_pct:
        should_refill = True

    if should_refill and primary_shield is not None and snapshot.net_liquidation_value > _ZERO:
        target_pct = max(cash_min_pct, shield_target)
        deficit_pct = max(_ZERO, target_pct - shield_actual)
        deficit_usd = _q2(snapshot.net_liquidation_value * (deficit_pct / _HUNDRED))
        if deficit_usd > _ZERO:
            fill_amt = min(remaining, deficit_usd)
            allocations[primary_shield] = fill_amt
            remaining = _q2(remaining - fill_amt)
            cash_floor_triggered = True
            notes.append(
                f"优先回补 {primary_shield} 安全垫：当前 {shield_actual}% < 目标 {target_pct}%，"
                f"分配 ${fill_amt}。"
            )

    if remaining > _ZERO:
        core_allocs = _route_amount_to_core_etfs(
            remaining,
            sleeves=sleeves,
            actual_pct=actual_pct,
            min_ticket=strategy.min_dca_ticket_usd,
            notes=notes,
        )
        for k, amt in core_allocs.items():
            allocations[k] = allocations.get(k, _ZERO) + amt

    lines = _build_routing_lines(allocations, sleeves=sleeves, actual_pct=actual_pct)

    return DCARoutingPlan(
        as_of=snapshot.as_of,
        active_preset=strategy.active_preset,
        total_amount_usd=total_amt,
        cash_floor_priority_triggered=cash_floor_triggered,
        lines=lines,
        notes=notes,
        shield_plan=effective_shield,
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


def _fmt_opt(val: Decimal | None, suffix: str = "") -> str:
    return f"{val}{suffix}" if val is not None else "N/A"


def format_shield_markdown(shield_plan: ShieldDeploymentPlan) -> str:
    """Render ATH drawdown SGOV shield status with target-cap levels and HY OAS soft brake."""
    b = shield_plan.benchmark
    hy_oas_str = (
        f"`{b.hy_oas_pct}%`" + (f" ({b.hy_oas_date})" if b.hy_oas_date else "")
        if b.hy_oas_pct is not None
        else "`N/A`"
    )
    lines: list[str] = [
        f"### SGOV 安全垫历史高点回撤阶梯看板（状态: `{shield_plan.regime.value}`）",
        f"> **{shield_plan.headline}**",
        "",
        (
            f"- **基准 `{b.benchmark_symbol}`**: 现价 `{_fmt_opt(b.current_price)}` / "
            f"历史高点 ATH `{_fmt_opt(b.ath_price)}` / "
            f"**距 ATH 回撤 `{_fmt_opt(b.drawdown_ath_pct, '%')}`** / "
            f"信用利差 HY OAS {hy_oas_str}"
        ),
        (
            f"- **安全垫现状**: 当前 `{shield_plan.shield_actual_pct}%` "
            f"(${shield_plan.shield_value_usd}) / 常态目标 `{shield_plan.shield_target_pct}%` / "
            f"运营底线 `{shield_plan.operational_floor_pct}%` / "
            f"可用弹药 `${shield_plan.deployable_shield_usd}`"
        ),
        (
            "- **目标水位锚定规则**: 距 ATH `-15%` → SGOV 目标 `3.5%` ｜ "
            "`-20%` → `2.0%` ｜ `-25%` → `0.5%`（打完即止，震荡不重复开火；"
            "HY OAS ≥ `6.5%` 亮黄灯提示人工复核信用风险）"
        ),
    ]

    if shield_plan.credit_risk_warning and shield_plan.credit_risk_message:
        lines.append(f"- {shield_plan.credit_risk_message}")

    if shield_plan.triggered_conditions:
        lines.append("- **已触发条件**: " + "; ".join(shield_plan.triggered_conditions))

    if shield_plan.is_actionable_deployment and shield_plan.deployment_lines:
        target_txt = (
            f"目标水位 {shield_plan.target_shield_after_deploy_pct}%"
            if shield_plan.target_shield_after_deploy_pct is not None
            else "目标水位"
        )
        lines.extend(
            [
                "",
                (
                    f"**建议从 SGOV 切出部署金额: `${shield_plan.recommended_deploy_usd}` "
                    f"({target_txt} | `RECOMMEND_ONLY`)**"
                ),
                "| 核心 ETF | 目标权重 | 当前权重 | 欠配缺口 | 建议加仓 |",
                "| :--- | ---: | ---: | ---: | ---: |",
            ]
        )
        for ln in shield_plan.deployment_lines:
            lines.append(
                f"| {ln.symbol} | {ln.target_pct}% | {ln.actual_pct}% | "
                f"{ln.deficit_pct}% | **${ln.allocated_usd}** |"
            )

    if shield_plan.notes:
        lines.append("")
        for note in shield_plan.notes:
            lines.append(f"- {note}")

    return "\n".join(lines)


def format_strategy_markdown(
    dca_plan: DCARoutingPlan,
    rebalance: RebalanceReport,
    *,
    shield_plan: ShieldDeploymentPlan | None = None,
) -> str:
    """Render Step A pure-deficit DCA routing, 5/25 rebalance check, and 52W shield."""
    effective_shield = shield_plan if shield_plan is not None else dca_plan.shield_plan

    lines: list[str] = [
        f"## Step A 策略执行与再平衡看板 (Preset: `{dca_plan.active_preset}`)",
        "",
        f"### 1. 本期纯欠配 DCA 资金路由 (${dca_plan.total_amount_usd})",
        "| 核心 ETF | 目标权重 | 当前权重 | 欠配缺口 | 本期建议买入 |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for ln in dca_plan.lines:
        lines.append(
            f"| {ln.symbol} | {ln.target_pct}% | {ln.actual_pct}% | "
            f"{ln.deficit_pct}% | **${ln.allocated_usd}** |"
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

    if effective_shield is not None:
        lines.append("")
        lines.append(format_shield_markdown(effective_shield))

    return "\n".join(lines)
