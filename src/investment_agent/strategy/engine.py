"""Deterministic Step A DCA routing and 5/25 threshold rebalancing engine."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from investment_agent.config.constitution import (
    AllocationStrategyConfig,
    InvestmentConstitution,
    SleeveRole,
    SleeveTarget,
)
from investment_agent.data_sources.macro_signals import MacroTriFactorSnapshot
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
        elif agg.asset_type == AssetType.EQUITY and "SATELLITE" in sleeves:
            actual_pct["SATELLITE"] += wt
            breakdowns["SATELLITE"][sym] = breakdowns["SATELLITE"].get(sym, _ZERO) + wt
        elif "SATELLITE" in sleeves:
            # Non-core unclassified ETFs also count against Satellite/non-core budget
            actual_pct["SATELLITE"] += wt
            breakdowns["SATELLITE"][sym] = breakdowns["SATELLITE"].get(sym, _ZERO) + wt

    return sleeves, {k: _q2(v) for k, v in actual_pct.items()}, breakdowns, prohibited_holdings


def _regime_multiplier(
    diag: TickerDiagnostic | None,
    *,
    undervalued_mult: Decimal = Decimal("1.25"),
    neutral_mult: Decimal = Decimal("1.00"),
    overvalued_mult: Decimal = Decimal("0.75"),
) -> tuple[Decimal, str]:
    if diag is None:
        return neutral_mult, f"Neutral ({neutral_mult:.2f}x)"
    val_r = diag.valuation.valuation_regime
    tech_r = diag.technicals.technical_regime
    if val_r == ValuationRegime.UNDERVALUED or tech_r == TechnicalRegime.OVERSOLD:
        return undervalued_mult, f"{val_r.value}/{tech_r.value} ({undervalued_mult:.2f}x)"
    if val_r == ValuationRegime.OVERVALUED and tech_r in {
        TechnicalRegime.OVERBOUGHT,
        TechnicalRegime.STRONG,
    }:
        return overvalued_mult, f"{val_r.value}/{tech_r.value} ({overvalued_mult:.2f}x)"
    return neutral_mult, f"{val_r.value}/{tech_r.value} ({neutral_mult:.2f}x)"


def _route_amount_to_core_etfs(
    amount_usd: Decimal,
    *,
    sleeves: dict[str, SleeveTarget],
    actual_pct: dict[str, Decimal],
    diag_map: dict[str, TickerDiagnostic],
    min_ticket: Decimal,
    notes: list[str],
    undervalued_mult: Decimal = Decimal("1.25"),
    neutral_mult: Decimal = Decimal("1.00"),
    overvalued_mult: Decimal = Decimal("0.75"),
) -> dict[str, Decimal]:
    """Deterministically route a USD amount strictly to underweight Core ETF sleeves (Scheme 5)."""
    eligible = [
        (k, s)
        for k, s in sleeves.items()
        if s.dca_eligible and s.role != SleeveRole.SATELLITE and s.target_pct > _ZERO
    ]
    if amount_usd <= _ZERO or not eligible:
        return {}

    scores: dict[str, Decimal] = {}
    mults: dict[str, tuple[Decimal, str]] = {}
    for k, s in eligible:
        mult, m_note = _regime_multiplier(
            diag_map.get(k),
            undervalued_mult=undervalued_mult,
            neutral_mult=neutral_mult,
            overvalued_mult=overvalued_mult,
        )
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
        raw_allocs[k] = _q2((amount_usd * sc) / total_score)

    # Consolidate tickets below min_dca_ticket_usd into highest-score sleeve
    top_sym = max(scores, key=lambda sym: scores[sym])
    small_sum = _ZERO
    for k in list(raw_allocs.keys()):
        if k != top_sym and raw_allocs[k] < min_ticket:
            small_sum += raw_allocs.pop(k)
    raw_allocs[top_sym] = raw_allocs.get(top_sym, _ZERO) + small_sum

    # Fix rounding penny drift on top_sym
    allocated_sum = sum(raw_allocs.values(), _ZERO)
    raw_allocs[top_sym] += amount_usd - allocated_sum

    return {k: amt for k, amt in raw_allocs.items() if amt > _ZERO}


def _build_routing_lines(
    allocations: dict[str, Decimal],
    *,
    sleeves: dict[str, SleeveTarget],
    actual_pct: dict[str, Decimal],
    diag_map: dict[str, TickerDiagnostic],
    undervalued_mult: Decimal = Decimal("1.25"),
    neutral_mult: Decimal = Decimal("1.00"),
    overvalued_mult: Decimal = Decimal("0.75"),
) -> list[DCARoutingLine]:
    lines: list[DCARoutingLine] = []
    for k, amt in sorted(allocations.items(), key=lambda kv: kv[1], reverse=True):
        s_cfg = sleeves[k]
        act = actual_pct.get(k, _ZERO)
        deficit = _q2(max(_ZERO, s_cfg.target_pct - act))
        mult, m_note = _regime_multiplier(
            diag_map.get(k),
            undervalued_mult=undervalued_mult,
            neutral_mult=neutral_mult,
            overvalued_mult=overvalued_mult,
        )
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
    return lines


def evaluate_shield_deployment(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    macro_signals: MacroTriFactorSnapshot,
    *,
    diagnostics: DiagnosticsReport | None = None,
) -> ShieldDeploymentPlan:
    """Evaluate Scheme 5+3 Tri-Factor SGOV Shield triggers and crisis Core ETF routing."""
    strategy = _require_strategy(constitution)
    cfg = strategy.shield_deployment
    sleeves, actual_pct, _, _ = _compute_sleeve_actuals(snapshot, strategy)
    diag_map: dict[str, TickerDiagnostic] = (
        {d.symbol.upper(): d for d in diagnostics.diagnostics} if diagnostics else {}
    )

    cash_min = constitution.get_parameter_decimal("investable_cash_min_pct") or Decimal("5")
    shield_keys = [k for k, s in sleeves.items() if s.role == SleeveRole.SHIELD]
    shield_actual = _q2(sum((actual_pct.get(k, _ZERO) for k in shield_keys), _ZERO))
    nlv = snapshot.net_liquidation_value
    shield_value_usd = _q2((shield_actual / _HUNDRED) * nlv) if nlv > _ZERO else _ZERO
    deployable_pct = max(_ZERO, shield_actual - cfg.min_operational_floor_pct)
    deployable_usd = _q2((deployable_pct / _HUNDRED) * nlv) if nlv > _ZERO else _ZERO

    notes: list[str] = []
    if macro_signals.warnings:
        notes.extend(f"Macro DQ warning: {w}" for w in macro_signals.warnings)

    if macro_signals.t10y2y_spread_pct is not None and macro_signals.t10y2y_spread_pct < _ZERO:
        notes.append(
            f"Macro Caution Light: Treasury yield curve inverted "
            f"(T10Y2Y={macro_signals.t10y2y_spread_pct}%); maintain discipline and avoid chasing."
        )

    if not cfg.enabled:
        return ShieldDeploymentPlan(
            as_of=snapshot.as_of,
            execution_mode=constitution.execution_mode,
            enabled=False,
            regime=ShieldRegime.NORMAL_HOLD,
            macro_signals=macro_signals,
            shield_target_pct=cash_min,
            shield_actual_pct=shield_actual,
            operational_floor_pct=cfg.min_operational_floor_pct,
            shield_value_usd=shield_value_usd,
            deployable_shield_usd=deployable_usd,
            headline="Tri-Factor SGOV Shield deployment disabled in constitution.",
            notes=notes,
        )

    baa = macro_signals.baa10y_spread_pct
    vix = macro_signals.vix
    dd = macro_signals.benchmark_drawdown_pct
    ecy = macro_signals.ecy_pct
    bench = macro_signals.benchmark_symbol

    # Check Tier 2 (Systemic Crisis — overrides valuation gate)
    t2_triggers: list[str] = []
    if baa is not None and baa >= cfg.t2_baa10y_min_pct:
        t2_triggers.append(f"BAA10Y credit spread {baa}% >= {cfg.t2_baa10y_min_pct}% (T2)")
    if vix is not None and vix >= cfg.t2_vix_min:
        t2_triggers.append(f"VIX {vix} >= {cfg.t2_vix_min} (T2)")
    if dd is not None and dd <= cfg.t2_drawdown_max_pct:
        t2_triggers.append(f"{bench} ATH drawdown {dd}% <= {cfg.t2_drawdown_max_pct}% (T2)")

    # Check Tier 1 (Macro Credit / Extreme Fear / Valuation-Gated Drawdown)
    t1_triggers: list[str] = []
    suppressed: list[str] = []
    if baa is not None and baa >= cfg.t1_baa10y_min_pct:
        t1_triggers.append(f"BAA10Y credit spread {baa}% >= {cfg.t1_baa10y_min_pct}% (T1)")
    if vix is not None and vix >= cfg.t1_vix_min:
        t1_triggers.append(f"VIX {vix} >= {cfg.t1_vix_min} (T1)")
    if dd is not None and dd <= cfg.t1_drawdown_max_pct:
        if ecy is not None and ecy >= cfg.t1_drawdown_ecy_min_pct:
            t1_triggers.append(
                f"{bench} ATH drawdown {dd}% <= {cfg.t1_drawdown_max_pct}% "
                f"with ECY {ecy}% >= {cfg.t1_drawdown_ecy_min_pct}% (T1)"
            )
        else:
            ecy_str = f"{ecy}%" if ecy is not None else "N/A"
            suppressed.append(
                f"{bench} ATH drawdown {dd}% <= {cfg.t1_drawdown_max_pct}%, "
                f"held by valuation gate (ECY {ecy_str} < {cfg.t1_drawdown_ecy_min_pct}%)"
            )

    # Evaluate calm-recovery refill gate (DD > -5% AND BAA10Y < 2.6%)
    dd_calm = dd is None or dd > cfg.refill_drawdown_min_pct
    baa_calm = baa is None or baa < cfg.refill_baa10y_max_pct
    refill_gate_open = dd_calm and baa_calm

    triggered_conditions: list[str] = []
    deploy_fraction = _ZERO
    refill_paused = False

    if t2_triggers:
        regime = ShieldRegime.DEPLOY_T2
        triggered_conditions = t2_triggers + t1_triggers
        deploy_fraction = cfg.t2_deploy_fraction_pct
        refill_paused = True
    elif t1_triggers:
        regime = ShieldRegime.DEPLOY_T1
        triggered_conditions = t1_triggers
        deploy_fraction = cfg.t1_deploy_fraction_pct
        refill_paused = True
    elif shield_actual < cash_min:
        if refill_gate_open:
            regime = ShieldRegime.REFILL_SHIELD
            refill_paused = False
        else:
            regime = ShieldRegime.RECOVERY_HOLD
            refill_paused = True
    else:
        regime = ShieldRegime.NORMAL_HOLD
        refill_paused = False

    recommended_deploy_usd = _ZERO
    deployment_lines: list[DCARoutingLine] = []

    if regime in {ShieldRegime.DEPLOY_T1, ShieldRegime.DEPLOY_T2}:
        cal = constitution.engine_calibration
        raw_deploy = _q2(deployable_usd * (deploy_fraction / _HUNDRED))
        min_ticket = strategy.min_dca_ticket_usd
        if deployable_usd < min_ticket:
            notes.append(
                f"Deployable SGOV shield (${deployable_usd}) is below min ticket "
                f"(${min_ticket}); holding {cfg.min_operational_floor_pct}% operational floor."
            )
        else:
            recommended_deploy_usd = max(raw_deploy, min(deployable_usd, min_ticket))
            route_notes: list[str] = []
            if cfg.deployment_routing == "voo_only" and bench in sleeves:
                allocs = {bench: recommended_deploy_usd}
            else:
                allocs = _route_amount_to_core_etfs(
                    recommended_deploy_usd,
                    sleeves=sleeves,
                    actual_pct=actual_pct,
                    diag_map=diag_map,
                    min_ticket=min_ticket,
                    notes=route_notes,
                    undervalued_mult=cal.dca_undervalued_multiplier,
                    neutral_mult=cal.dca_neutral_multiplier,
                    overvalued_mult=cal.dca_overvalued_multiplier,
                )
            deployment_lines = _build_routing_lines(
                allocs,
                sleeves=sleeves,
                actual_pct=actual_pct,
                diag_map=diag_map,
                undervalued_mult=cal.dca_undervalued_multiplier,
                neutral_mult=cal.dca_neutral_multiplier,
                overvalued_mult=cal.dca_overvalued_multiplier,
            )
            notes.extend(route_notes)
            notes.append(
                f"RECOMMEND_ONLY: Deploy ${recommended_deploy_usd} ({deploy_fraction}% of "
                f"${deployable_usd} deployable shield above "
                f"{cfg.min_operational_floor_pct}% floor) "
                "into underweight Core ETFs; zero sells, zero satellite routing."
            )
        tier_label = "T2 Systemic Crisis" if regime == ShieldRegime.DEPLOY_T2 else "T1 Macro Stress"
        headline = (
            f"[{tier_label}] Recommend deploying ${recommended_deploy_usd} from SGOV shield "
            f"into underweight Core ETFs (RECOMMEND_ONLY)."
        )
    elif regime == ShieldRegime.REFILL_SHIELD:
        headline = (
            f"[REFILL READY] Shield {shield_actual}% < {cash_min}% floor and market is calm "
            f"(DD > {cfg.refill_drawdown_min_pct}%, BAA10Y < {cfg.refill_baa10y_max_pct}%); "
            "monthly DCA refills SGOV first."
        )
    elif regime == ShieldRegime.RECOVERY_HOLD:
        headline = (
            f"[RECOVERY HOLD] Shield {shield_actual}% < {cash_min}%, but market not yet calm; "
            "SGOV refill paused so monthly DCA keeps buying discounted Core ETFs."
        )
        notes.append(
            f"SGOV refill gated until {bench} DD > {cfg.refill_drawdown_min_pct}% AND "
            f"BAA10Y < {cfg.refill_baa10y_max_pct}%."
        )
    else:
        headline = (
            f"[NORMAL HOLD] No tri-factor crisis trigger; keep {shield_actual}% SGOV shield "
            "intact and route 100% of monthly DCA to underweight Core ETFs."
        )

    if suppressed:
        notes.extend(f"Valuation gate active: {s}" for s in suppressed)

    return ShieldDeploymentPlan(
        as_of=snapshot.as_of,
        execution_mode=constitution.execution_mode,
        enabled=True,
        regime=regime,
        macro_signals=macro_signals,
        shield_target_pct=cash_min,
        shield_actual_pct=shield_actual,
        operational_floor_pct=cfg.min_operational_floor_pct,
        shield_value_usd=shield_value_usd,
        deployable_shield_usd=deployable_usd,
        recommended_deploy_usd=recommended_deploy_usd,
        deploy_fraction_pct=deploy_fraction,
        refill_gate_open=refill_gate_open,
        refill_paused=refill_paused,
        triggered_conditions=triggered_conditions,
        suppressed_conditions=suppressed,
        deployment_lines=deployment_lines,
        headline=headline,
        notes=notes,
    )


def route_monthly_dca(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    *,
    amount_usd: Decimal | None = None,
    diagnostics: DiagnosticsReport | None = None,
    macro_signals: MacroTriFactorSnapshot | None = None,
) -> DCARoutingPlan:
    """Route monthly DCA cash strictly to underweight Core ETF sleeves (Scheme 5+3)."""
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

    shield_plan: ShieldDeploymentPlan | None = None
    if macro_signals is not None:
        shield_plan = evaluate_shield_deployment(
            snapshot,
            constitution,
            macro_signals,
            diagnostics=diagnostics,
        )

    notes: list[str] = []
    remaining = total_amt
    allocations: dict[str, Decimal] = {}
    cash_floor_triggered = False

    # 1. IPS Cash Floor Guardrail: refill SGOV first unless Scheme 5+3 refill gate pauses it
    cash_min = constitution.get_parameter_decimal("investable_cash_min_pct") or Decimal("5")
    shield_keys = [k for k, s in sleeves.items() if s.role == SleeveRole.SHIELD]
    shield_actual = sum((actual_pct.get(k, _ZERO) for k in shield_keys), _ZERO)
    refill_paused = shield_plan.refill_paused if shield_plan is not None else False

    if shield_actual < cash_min and snapshot.net_liquidation_value > _ZERO and shield_keys:
        if refill_paused:
            notes.append(
                f"Cash/Shield actual {shield_actual}% < {cash_min}%, but Scheme 5+3 macro gate "
                f"({shield_plan.regime.value if shield_plan else 'HOLD'}) paused SGOV refill; "
                "routing 100% of monthly DCA to discounted Core ETFs."
            )
        else:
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
    cal = constitution.engine_calibration
    if remaining > _ZERO:
        core_allocs = _route_amount_to_core_etfs(
            remaining,
            sleeves=sleeves,
            actual_pct=actual_pct,
            diag_map=diag_map,
            min_ticket=strategy.min_dca_ticket_usd,
            notes=notes,
            undervalued_mult=cal.dca_undervalued_multiplier,
            neutral_mult=cal.dca_neutral_multiplier,
            overvalued_mult=cal.dca_overvalued_multiplier,
        )
        for k, amt in core_allocs.items():
            allocations[k] = allocations.get(k, _ZERO) + amt

    lines = _build_routing_lines(
        allocations,
        sleeves=sleeves,
        actual_pct=actual_pct,
        diag_map=diag_map,
        undervalued_mult=cal.dca_undervalued_multiplier,
        neutral_mult=cal.dca_neutral_multiplier,
        overvalued_mult=cal.dca_overvalued_multiplier,
    )

    return DCARoutingPlan(
        as_of=snapshot.as_of,
        active_preset=strategy.active_preset,
        total_amount_usd=total_amt,
        cash_floor_priority_triggered=cash_floor_triggered,
        lines=lines,
        notes=notes,
        shield_plan=shield_plan,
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
    """Render Scheme 5+3 Macro Tri-Factor Thermometer & SGOV Shield plan as markdown."""
    m = shield_plan.macro_signals
    lines: list[str] = [
        f"### 宏观三因子安全垫看板（方案 5+3 | 状态: `{shield_plan.regime.value}`）",
        f"> **{shield_plan.headline}**",
        "",
        "| 宏观因子 | 当前读数 | T1 压力线 (40%) | T2 危机线 (55%) | 备注 |",
        "| :--- | ---: | :---: | :---: | :--- |",
        (
            f"| 信用利差 `BAA10Y` | {_fmt_opt(m.baa10y_spread_pct, '%')} "
            f"| >= 3.0% | >= 3.5% | FRED ({m.baa10y_date or 'N/A'}) |"
        ),
        (
            f"| 恐慌指数 `VIX` | {_fmt_opt(m.vix)} "
            f"| >= 35 | >= 45 | CBOE 实时情绪 |"
        ),
        (
            f"| `{m.benchmark_symbol}` 距高点回撤 | {_fmt_opt(m.benchmark_drawdown_pct, '%')} "
            f"| <= -15% (且 ECY>=2.0%) | <= -25% | 现价 {_fmt_opt(m.benchmark_price, '')} / "
            f"ATH {_fmt_opt(m.benchmark_ath, '')} |"
        ),
        (
            f"| 实际超额收益率 `ECY (DFII10)` | {_fmt_opt(m.ecy_pct, '%')} "
            "| >= 2.0% (T1回撤门控) | 危机免门控 | "
            f"PE/CAPE {_fmt_opt(m.valuation_multiple)} − "
            f"实际10Y {_fmt_opt(m.real_10y_yield_pct, '%')} |"
        ),
        (
            f"| 美债曲线 `T10Y2Y` | {_fmt_opt(m.t10y2y_spread_pct, '%')} "
            f"| 仅警灯 | 仅警灯 | <0% 倒挂提示勿追高 |"
        ),
        "",
        (
            f"- **安全垫现状**: 当前 `{shield_plan.shield_actual_pct}%` "
            f"(${shield_plan.shield_value_usd}) / 目标 `{shield_plan.shield_target_pct}%` / "
            f"运营底线 `{shield_plan.operational_floor_pct}%` / "
            f"可部署子弹 `${shield_plan.deployable_shield_usd}`"
        ),
    ]

    if shield_plan.triggered_conditions:
        lines.append("- **已触发共振条件**: " + "; ".join(shield_plan.triggered_conditions))
    if shield_plan.suppressed_conditions:
        lines.append("- **估值门控拦截**: " + "; ".join(shield_plan.suppressed_conditions))

    if shield_plan.is_actionable_deployment and shield_plan.deployment_lines:
        lines.extend(
            [
                "",
                (
                    f"**建议从 SGOV 切出部署金额: `${shield_plan.recommended_deploy_usd}` "
                    f"({shield_plan.deploy_fraction_pct}% 可部署安全垫 | `RECOMMEND_ONLY`)**"
                ),
                "| 标的桶 | 目标权重 | 当前权重 | 欠配缺口 | 估值/技术乘数 | 建议危机加仓 |",
                "| :--- | ---: | ---: | ---: | :---: | ---: |",
            ]
        )
        for ln in shield_plan.deployment_lines:
            lines.append(
                f"| {ln.symbol} | {ln.target_pct}% | {ln.actual_pct}% | "
                f"{ln.deficit_pct}% | {ln.regime_note} | **${ln.allocated_usd}** |"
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
    """Render Step A DCA routing, 5/25 rebalance check, and Scheme 5+3 shield dashboard."""
    effective_shield = shield_plan if shield_plan is not None else dca_plan.shield_plan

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

    if effective_shield is not None:
        lines.append("")
        lines.append(format_shield_markdown(effective_shield))

    return "\n".join(lines)
