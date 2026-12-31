"""Deterministic P0-P2 + 4-State Satellite Gate engine (PRD v1.6)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from investment_agent.analytics.metrics import evaluate_ips_constraints
from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.data_sources.sec_edgar import FundamentalSummary
from investment_agent.models.domain import AssetType, PortfolioSnapshot
from investment_agent.pdi.models import (
    ConfidenceLevel,
    FundamentalsStatus,
    P1Alert,
    PDIAction,
    PDIRecommendation,
    PDIRunResult,
    ResolutionPriority,
    SatelliteGateStatus,
    ThesisRecord,
    ValuationAnchor,
)

if TYPE_CHECKING:
    from investment_agent.knowledge.models import (
        DossierSummary,
        IndustryTrackSummary,
        ScopedOverride,
    )

_Q2 = Decimal("0.01")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_Q2, rounding=ROUND_HALF_UP)


def _map_dossier_status(raw: str | None) -> FundamentalsStatus:
    val = (raw or "").strip().lower()
    if val == "healthy":
        return FundamentalsStatus.HEALTHY
    if val == "watch":
        return FundamentalsStatus.WATCH
    if val == "deteriorating":
        return FundamentalsStatus.DETERIORATING
    if val == "invalidated":
        return FundamentalsStatus.INVALIDATED
    return FundamentalsStatus.UNKNOWN


def _compute_sizing_hint(
    *,
    gate: SatelliteGateStatus,
    weight_pct: Decimal,
    nlv: Decimal,
    single_stock_cap_pct: Decimal,
    target_weight_pct: Decimal,
) -> tuple[str, Decimal | None]:
    """Compute 3-tranche sizing hint and recommended USD tranche budget (PRD v1.8)."""
    if gate in {SatelliteGateStatus.CIRCUIT_BREAKER_HOLD, SatelliteGateStatus.EXIT_KILL_CRITERIA}:
        return "风险/证伪态，严禁加仓", Decimal("0.00")
    if gate == SatelliteGateStatus.PROFIT_TAKE_TRIM:
        return "极端高估或超软上限，评估分批锁利减仓（注意加州税务批次）", Decimal("0.00")
    if weight_pct > single_stock_cap_pct:
        return f"已超 {single_stock_cap_pct}% 买入硬上限，严禁加仓", Decimal("0.00")
    if gate not in {SatelliteGateStatus.GREEN_STARTER, SatelliteGateStatus.GREEN_BUY_ZONE}:
        return "", None
    if nlv <= Decimal("0"):
        return f"目标仓位 {target_weight_pct:.1f}%（分 3 梯队建仓）", None

    target_usd = _q2(nlv * target_weight_pct / Decimal("100"))
    tranche_usd = _q2(target_usd / Decimal("3"))
    current_mv = _q2(nlv * weight_pct / Decimal("100"))

    if gate == SatelliteGateStatus.GREEN_STARTER:
        remaining = max(Decimal("0.00"), _q2(tranche_usd - current_mv))
        if remaining <= Decimal("0"):
            return (
                f"底仓 1/3 已就位（目标 {target_weight_pct:.1f}%），等跌入深买区补齐 2/3",
                Decimal("0.00"),
            )
        return (
            f"合理建仓区：1/3 底仓梯队，建议投入 ${remaining:.2f}"
            f"（目标 {target_weight_pct:.1f}% 中的 1/3）",
            remaining,
        )

    remaining = max(Decimal("0.00"), _q2(target_usd - current_mv))
    if remaining <= Decimal("0"):
        return (
            f"已达初始目标仓位 {target_weight_pct:.1f}%，持有观察"
            f"（硬上限 {single_stock_cap_pct}%）",
            Decimal("0.00"),
        )
    step_usd = min(remaining, tranche_usd)
    return (
        f"深度击球区：可按 1/3 梯队分批补齐剩余 ${remaining:.2f}（单批约 ${step_usd:.2f}）",
        step_usd,
    )


def _evaluate_satellite_symbol(
    *,
    sym: str,
    current_price: Decimal,
    weight_pct: Decimal,
    nlv: Decimal,
    snapshot_as_of,
    ref_date,
    max_age: int,
    single_stock_cap_pct: Decimal,
    cal,
    dossier: DossierSummary | None,
    thesis: ThesisRecord | None,
    valuation: ValuationAnchor | None,
    edgar: FundamentalSummary | None,
    item_p1_alerts: list[str],
    industries_map: dict[str, IndustryTrackSummary],
    is_watchlist: bool,
    overrides: list[ScopedOverride] | None,
) -> PDIRecommendation:
    evidence: list[str] = []
    risks: list[str] = list(item_p1_alerts)
    cb_reasons: list[str] = []
    pending_unfreeze: list[str] = []
    kc_reasons: list[str] = []
    missing_reasons: list[str] = []
    yellow_reasons: list[str] = []
    pct_confidence = ""

    deep_buy_low: Decimal | None = None
    buy_zone_price: Decimal | None = None
    starter_buy_price: Decimal | None = None
    fair_value_mid: Decimal | None = None
    fair_value_high: Decimal | None = None
    trim_zone_price: Decimal | None = None
    est_5y_irr: Decimal | None = None
    industry_slug = ""
    industry_regime = ""
    industry_note = ""
    default_target = _q2(
        (cal.satellite_initial_target_min_pct + cal.satellite_initial_target_max_pct)
        / Decimal("2")
    )
    target_weight_pct = default_target

    # 1. Automated SEC EDGAR Form 12b-25 late-filing check (highest-priority circuit breaker)
    if edgar is not None and (edgar.has_12b25_late_filing or edgar.form_12b25_alerts):
        cb_reasons.extend(
            edgar.form_12b25_alerts or ["SEC EDGAR 检测到 Form 12b-25 延迟财报披露"]
        )
    if edgar is not None and edgar.hard_red_flags:
        risks.extend(edgar.hard_red_flags)

    # 2. Dossier Frontmatter Contract check (PRD v1.6.1–v1.8)
    if dossier is not None:
        effective_status = _map_dossier_status(dossier.status)
        deep_buy_low = dossier.deep_buy_low_price
        buy_zone_price = dossier.buy_zone_price
        starter_buy_price = dossier.starter_buy_price
        fair_value_mid = dossier.fair_value_mid_price
        fair_value_high = dossier.fair_value_high_price
        trim_zone_price = dossier.trim_zone_price
        est_5y_irr = dossier.estimated_5y_irr_pct
        reviewed_date = dossier.last_reviewed
        pct_confidence = dossier.percentile_confidence.strip().upper() or "MISSING"
        if dossier.initial_target_weight_pct is not None and dossier.initial_target_weight_pct > 0:
            target_weight_pct = dossier.initial_target_weight_pct
        industry_slug = dossier.industry_slug.strip().lower()
        if industry_slug and industry_slug in industries_map:
            ind = industries_map[industry_slug]
            industry_regime = ind.trend_regime
            industry_note = ind.one_line_trend or f"{ind.name} ({ind.trend_regime})"

        if dossier.circuit_breaker_flags:
            cb_reasons.extend(dossier.circuit_breaker_flags)
        if dossier.pending_unfreeze_conditions:
            pending_unfreeze = [c.condition for c in dossier.pending_unfreeze_conditions]
            cb_reasons.append(
                "存在未解除的对称解封条件：" + "；".join(pending_unfreeze)
            )
        if dossier.research_signal == "CIRCUIT_BREAKER_HOLD":
            cb_reasons.append("标的档案标记为 CIRCUIT_BREAKER_HOLD")

        if dossier.kill_criteria_triggered:
            kc_reasons.append("标的档案 kill_criteria_triggered=true")
        if dossier.kill_criteria_reasons:
            kc_reasons.extend(dossier.kill_criteria_reasons)
        if effective_status == FundamentalsStatus.INVALIDATED:
            kc_reasons.append("标的档案 status=INVALIDATED（核心投资逻辑已证伪）")
        if dossier.research_signal == "EXIT_KILL_CRITERIA":
            kc_reasons.append("标的档案标记为 EXIT_KILL_CRITERIA")

        if dossier.profit_engine:
            evidence.append(f"真实利润引擎：{dossier.profit_engine}")
        if dossier.research_signal == "YELLOW_ANTI_FOMO":
            yellow_reasons.append(
                "AI 投研层标记 YELLOW_ANTI_FOMO（交叉背离 / 绝对合理性 / 周期高位 / 防抖带）"
            )
        if dossier.guidance_trend.strip().upper() == "CUT":
            yellow_reasons.append(
                "业绩指引下调/核心增速失速（guidance_trend=CUT），严禁左侧接飞刀"
            )
        if dossier.red_team_status.strip().upper() == "CONCERNS_UNRESOLVED":
            yellow_reasons.append(
                "空头红队存在未化解高危异议（red_team_status=CONCERNS_UNRESOLVED），"
                "压制为 YELLOW_ANTI_FOMO"
            )
            if dossier.red_team_concerns:
                risks.extend(
                    f"红队质询：{concern}" for concern in dossier.red_team_concerns
                )
    elif thesis is not None:
        effective_status = thesis.status
        buy_zone_price = valuation.bear_value if valuation is not None else None
        reviewed_date = thesis.last_reviewed or thesis.as_of
        pct_confidence = "HIGH" if buy_zone_price is not None else "MISSING"
        if thesis.status == FundamentalsStatus.INVALIDATED:
            kc_reasons.append("ThesisRecord 状态为 INVALIDATED（核心投资逻辑已证伪）")
        if thesis.kill_criteria:
            risks.extend(thesis.kill_criteria)
    else:
        effective_status = FundamentalsStatus.UNKNOWN
        reviewed_date = None
        pct_confidence = "MISSING"
        missing_reasons.append(f"缺少标的档案 knowledge/dossiers/{sym}.md")

    # Freshness, valid_until & percentile_confidence checks
    if dossier is not None or thesis is not None:
        if reviewed_date is None:
            missing_reasons.append("档案缺少 last_reviewed 复核日期")
        else:
            age_days = (ref_date - reviewed_date).days
            if age_days > max_age:
                missing_reasons.append(
                    f"档案已过期（last_reviewed={reviewed_date.isoformat()}，"
                    f"距今 {age_days} 天 > {max_age} 天）"
                )
            if (
                edgar is not None
                and edgar.filed_date is not None
                and reviewed_date < edgar.filed_date
            ):
                missing_reasons.append(
                    f"档案复核日 ({reviewed_date.isoformat()}) 早于最新 SEC "
                    f"{edgar.filing_form or '10-K/10-Q'} ({edgar.filed_date.isoformat()})"
                )
        if (
            dossier is not None
            and dossier.valid_until is not None
            and ref_date > dossier.valid_until
        ):
            missing_reasons.append(
                f"档案已超过 valid_until ({dossier.valid_until.isoformat()})"
            )
        if pct_confidence == "MISSING":
            missing_reasons.append("percentile_confidence=MISSING（缺少精确历史分位序列）")
        elif pct_confidence == "LOW":
            yellow_reasons.append(
                "percentile_confidence=LOW（有效动态窗口 < 12 季度，禁止自动亮绿灯）"
            )
        elif (buy_zone_price is None or buy_zone_price <= Decimal("0")) and (
            starter_buy_price is None or starter_buy_price <= Decimal("0")
        ):
            missing_reasons.append(
                "档案缺少 buy_zone_price 或 starter_buy_price（动态窗口买入参考价）"
            )
    if current_price <= Decimal("0"):
        missing_reasons.append("缺少当前实时市价")

    # Evaluate Priority 4: PROFIT_TAKE_TRIM (held positions only; unheld stay YELLOW_ANTI_FOMO)
    trim_reasons: list[str] = []
    if not is_watchlist:
        rf_threshold = cal.default_risk_free_rate_pct + cal.trim_max_5y_irr_spread_over_rf_pct
        if (
            trim_zone_price is not None
            and current_price >= trim_zone_price
            and (est_5y_irr is None or est_5y_irr < rf_threshold)
        ):
            irr_txt = f"{est_5y_irr}%" if est_5y_irr is not None else "N/A"
            trim_reasons.append(
                f"触及泡沫止盈线（现价 ${current_price} >= ${trim_zone_price}，5Y 隐含回报 "
                f"{irr_txt} < 美债+2% 门槛 {rf_threshold}%）"
            )
        fair_gate = fair_value_mid or buy_zone_price
        if (
            weight_pct > cal.winner_soft_cap_pct
            and fair_gate is not None
            and current_price >= fair_gate
        ):
            trim_reasons.append(
                f"权重 {weight_pct}% 突破 {cal.winner_soft_cap_pct}% 赢家漂移软上限"
                f"（现价 ${current_price} >= 估值中枢/买线 ${fair_gate}）"
            )
        if dossier is not None and dossier.research_signal == "PROFIT_TAKE_TRIM":
            trim_reasons.append("标的档案标记为 PROFIT_TAKE_TRIM")

    # Strict 1->6 priority (PRD v1.8):
    # 1. CIRCUIT_BREAKER_HOLD > 2. EXIT_KILL_CRITERIA > 3. GRAY_DATA_MISSING
    # > 4. PROFIT_TAKE_TRIM > 5. YELLOW_ANTI_FOMO > 6. GREEN_STARTER / GREEN_BUY_ZONE
    assumptions_stale = bool(missing_reasons)
    in_starter_band = bool(
        starter_buy_price is not None
        and current_price < starter_buy_price
        and (buy_zone_price is None or current_price >= buy_zone_price)
    )
    starter_irr_ok = bool(
        est_5y_irr is not None and est_5y_irr >= cal.starter_min_5y_irr_pct
    )

    if cb_reasons:
        gate = SatelliteGateStatus.CIRCUIT_BREAKER_HOLD
        priority = ResolutionPriority.P2
        rule_code = "NODE3_CIRCUIT_BREAKER_HOLD"
        confidence = ConfidenceLevel.HIGH
        conflict_note = "一票否决熔断（防接飞刀）：" + "；".join(cb_reasons)
        risks.extend(cb_reasons)
        re_eval = (
            "必须逐条核验 unfreeze_conditions 全部 cleared 后方可解封，"
            "严禁仅凭股价反弹解除熔断。"
        )
        requires_challenge = True
    elif kc_reasons:
        gate = SatelliteGateStatus.EXIT_KILL_CRITERIA
        priority = ResolutionPriority.P2
        rule_code = "NODE3_EXIT_KILL_CRITERIA"
        confidence = ConfidenceLevel.HIGH
        conflict_note = "基本面证伪/触发 Kill Criteria，无视资本利得税负优先清仓：" + "；".join(
            kc_reasons
        )
        risks.extend(kc_reasons)
        re_eval = "请核验清仓计划并更新决策日志；未彻底修复商业引擎前严禁抄底。"
        requires_challenge = True
    elif missing_reasons:
        gate = SatelliteGateStatus.GRAY_DATA_MISSING
        priority = ResolutionPriority.P2
        rule_code = "NODE3_GRAY_DATA_MISSING"
        confidence = ConfidenceLevel.LOW
        conflict_note = "缺一手数据或档案过期，拒绝亮灯：" + "；".join(missing_reasons)
        risks.extend(missing_reasons)
        re_eval = f"请运行 AI Skill v1.4.0 体检并更新 knowledge/dossiers/{sym}.md。"
        requires_challenge = True
    elif trim_reasons:
        gate = SatelliteGateStatus.PROFIT_TAKE_TRIM
        priority = ResolutionPriority.P2
        rule_code = "NODE3_PROFIT_TAKE_TRIM"
        confidence = ConfidenceLevel.HIGH
        conflict_note = "分批锁利减仓评估（加州 Taxable 优先结合 TLH/长期批次）：" + "；".join(
            trim_reasons
        )
        evidence.append(conflict_note)
        re_eval = "结合 tax-report 长期/亏损批次与 tax-switch-check 分批锁利。"
        requires_challenge = True
    elif (
        yellow_reasons
        or (starter_buy_price is not None and current_price >= starter_buy_price)
        or (in_starter_band and not starter_irr_ok)
        or (
            starter_buy_price is None
            and buy_zone_price is not None
            and current_price >= buy_zone_price
        )
    ):
        gate = SatelliteGateStatus.YELLOW_ANTI_FOMO
        priority = ResolutionPriority.P3
        rule_code = "NODE3_YELLOW_ANTI_FOMO"
        confidence = (
            ConfidenceLevel.MEDIUM if pct_confidence == "LOW" else ConfidenceLevel.HIGH
        )
        if starter_buy_price is not None and current_price >= starter_buy_price:
            yellow_reasons.append(
                f"当前价 ${current_price} >= 合理建仓上限(P45) ${starter_buy_price}"
            )
        elif in_starter_band and not starter_irr_ok:
            irr_txt = f"{est_5y_irr}%" if est_5y_irr is not None else "MISSING"
            yellow_reasons.append(
                f"位于合理建仓带 ${buy_zone_price}-${starter_buy_price}，"
                f"但 5Y 隐含回报 ({irr_txt}) < {cal.starter_min_5y_irr_pct}% 门槛"
            )
        elif (
            starter_buy_price is None
            and buy_zone_price is not None
            and current_price >= buy_zone_price
        ):
            yellow_reasons.append(
                f"当前价 ${current_price} >= 动态窗口 30% 分位买入线 ${buy_zone_price}"
            )
        conflict_note = "拦截追涨 / 观察区：" + "；".join(yellow_reasons)
        evidence.append(conflict_note)
        re_eval = (
            f"价格回落至 ${buy_zone_price} 以下或下次季报复核后重评。"
            if buy_zone_price is not None
            else "待有效窗口满 12 季度或下次季报复核后重评。"
        )
        requires_challenge = False
    elif in_starter_band and starter_irr_ok:
        gate = SatelliteGateStatus.GREEN_STARTER
        priority = ResolutionPriority.P3
        rule_code = "NODE3_GREEN_STARTER"
        confidence = ConfidenceLevel.HIGH
        conflict_note = ""
        evidence.append(
            f"当前价 ${current_price} 处于合理建仓区 [${buy_zone_price}, ${starter_buy_price}) "
            f"且 5Y 隐含回报 {est_5y_irr}% >= {cal.starter_min_5y_irr_pct}%，允许建 1/3 底仓。"
        )
        re_eval = f"若继续回调至深买线 ${buy_zone_price} 以下可补齐剩余 2/3；季报后复核。"
        requires_challenge = bool(item_p1_alerts)
    else:
        gate = SatelliteGateStatus.GREEN_BUY_ZONE
        priority = ResolutionPriority.P3
        rule_code = "NODE3_GREEN_BUY_ZONE"
        confidence = ConfidenceLevel.HIGH
        conflict_note = ""
        evidence.append(
            f"当前价 ${current_price} < 动态窗口 30% 分位买入线 ${buy_zone_price}，"
            "无熔断且 HIGH 置信档案有效，允许分批建仓/长持。"
        )
        re_eval = "下次季报发布后或价格涨破买入线时复核。"
        requires_challenge = bool(item_p1_alerts)

    sizing_hint, tranche_budget = _compute_sizing_hint(
        gate=gate,
        weight_pct=weight_pct,
        nlv=nlv,
        single_stock_cap_pct=single_stock_cap_pct,
        target_weight_pct=target_weight_pct,
    )

    rec = PDIRecommendation(
        symbol=sym,
        current_price=current_price,
        is_watchlist=is_watchlist,
        bear_value=valuation.bear_value if valuation else None,
        base_value=valuation.base_value if valuation else None,
        bull_value=valuation.bull_value if valuation else None,
        deep_buy_low_price=deep_buy_low,
        buy_zone_price=buy_zone_price,
        starter_buy_price=starter_buy_price,
        fair_value_mid_price=fair_value_mid,
        fair_value_high_price=fair_value_high,
        trim_zone_price=trim_zone_price,
        estimated_5y_irr_pct=est_5y_irr,
        percentile_confidence=pct_confidence,
        fundamentals_status=effective_status,
        portfolio_weight_pct=weight_pct,
        action=None,
        satellite_gate=gate,
        sizing_hint=sizing_hint,
        tranche_budget_usd=tranche_budget,
        industry_slug=industry_slug,
        industry_trend_regime=industry_regime,
        industry_context_note=industry_note,
        circuit_breaker_reasons=cb_reasons,
        unfreeze_conditions=pending_unfreeze,
        p1_alerts=item_p1_alerts,
        resolution_priority=priority,
        conflict_resolution_note=conflict_note,
        evidence=evidence,
        core_risks=risks or ["定期跟踪季报与 5 格体检卡。"],
        confidence=confidence,
        re_eval_trigger=re_eval,
        requires_pre_trade_challenge=requires_challenge,
        assumptions_stale=assumptions_stale,
        rule_code=rule_code,
        as_of=snapshot_as_of,
    )
    return _apply_overrides(rec, overrides, ref_date=ref_date, max_ttl=cal.max_override_ttl_days)


def evaluate_portfolio_decisions(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    *,
    dossiers: dict[str, DossierSummary] | None = None,
    theses: dict[str, ThesisRecord] | None = None,
    valuations: dict[str, ValuationAnchor] | None = None,
    sector_by_symbol: dict[str, str] | None = None,
    peak_nlv: Decimal | None = None,
    fundamentals_by_symbol: dict[str, FundamentalSummary] | None = None,
    max_thesis_age_days: int | None = None,
    overrides: list[ScopedOverride] | None = None,
    watchlist_prices: dict[str, Decimal] | None = None,
    industries_by_slug: dict[str, IndustryTrackSummary] | None = None,
) -> PDIRunResult:
    """Evaluate held positions and unheld watchlist dossiers under PRD v1.8 deterministic rules.

    - P0: Data Quality Gate blocks all formal recommendations on critical anomalies.
    - P1: Single-stock > 15% buy hard cap (15%-25% winner drift buffer), sector cap,
      cash floor, and prohibited assets emit independent P1Alert banners.
    - Core ETFs: Never Trim on valuation; DCA follows pure underweight deficit.
    - Satellite Equities (held + watchlist): Locked 6-state lifecycle priority:
        1. CIRCUIT_BREAKER_HOLD > 2. EXIT_KILL_CRITERIA > 3. GRAY_DATA_MISSING
        > 4. PROFIT_TAKE_TRIM > 5. YELLOW_ANTI_FOMO > 6. GREEN_STARTER / GREEN_BUY_ZONE
    - Industry trend context is strictly advisory (never alters satellite_gate).
    """
    if not snapshot.dq_report.passed:
        reasons = [f"{issue.code}: {issue.message}" for issue in snapshot.dq_report.critical_issues]
        return PDIRunResult(
            as_of=snapshot.as_of,
            blocked_by_dq=True,
            dq_block_reasons=reasons,
            recommendations=[],
        )

    ips_check = evaluate_ips_constraints(
        snapshot,
        constitution,
        sector_by_symbol=sector_by_symbol,
        peak_nlv=peak_nlv,
    )
    cal = constitution.engine_calibration
    max_age = max_thesis_age_days if max_thesis_age_days is not None else cal.max_dossier_age_days
    single_stock_cap_pct = constitution.get_parameter_decimal("max_single_stock_pct") or Decimal(
        "15"
    )
    dossiers_map = {k.upper(): v for k, v in (dossiers or {}).items()}
    theses_map = {k.upper(): v for k, v in (theses or {}).items()}
    val_map = {k.upper(): v for k, v in (valuations or {}).items()}
    sectors_map = {k.upper(): v for k, v in (sector_by_symbol or {}).items()}
    fundamentals_map = {k.upper(): v for k, v in (fundamentals_by_symbol or {}).items()}
    wl_prices_map = {k.upper(): v for k, v in (watchlist_prices or {}).items()}
    industries_map = {k.strip().lower(): v for k, v in (industries_by_slug or {}).items()}
    prohibited_set: set[str] = (
        constitution.allocation_strategy.prohibited_set()
        if constitution.allocation_strategy is not None
        else set()
    )
    etf_sleeve_symbols: set[str] = set()
    if constitution.allocation_strategy is not None:
        from investment_agent.config.constitution import SleeveRole

        for s_sym, s_cfg in constitution.allocation_strategy.resolved_sleeves().items():
            if s_cfg.role in {SleeveRole.CORE_ETF, SleeveRole.SHIELD}:
                etf_sleeve_symbols.add(s_sym.upper())
                etf_sleeve_symbols.update(p.upper() for p in s_cfg.proxy_symbols)
    ref_date = snapshot.as_of.date()
    nlv = snapshot.net_liquidation_value

    p1_alerts: list[P1Alert] = []
    if ips_check.cash_floor_breached:
        p1_alerts.append(
            P1Alert(
                symbol="PORTFOLIO",
                alert_type="CASH_FLOOR",
                message=(
                    f"P1 现金底线告警：可用现金 {ips_check.concentration.investable_cash_pct}% "
                    "低于 IPS 最低底线，优先回补 SGOV。"
                ),
            )
        )

    recommendations: list[PDIRecommendation] = []
    held_symbols: set[str] = set()
    for agg in snapshot.aggregated_positions:
        sym = agg.symbol.upper()
        held_symbols.add(sym)
        current_price = agg.market_price or Decimal("0")
        dossier = dossiers_map.get(sym)
        thesis = theses_map.get(sym)
        valuation = val_map.get(sym)
        edgar = fundamentals_map.get(sym)
        sector = sectors_map.get(sym)

        stock_breached = sym in ips_check.breached_single_stocks
        sector_breached = bool(sector and sector in ips_check.breached_sectors)
        is_prohibited = sym in prohibited_set
        effective_asset_type = (
            AssetType.ETF
            if (agg.asset_type == AssetType.ETF or sym in etf_sleeve_symbols or is_prohibited)
            else agg.asset_type
        )

        item_p1_alerts: list[str] = []
        if is_prohibited:
            msg = (
                f"P1 违禁品清退 ({sym})：杠杆/主题衰减 ETF 严禁持有（0% 红线），"
                "请评估税务最优路径清仓并转入核心 ETF。"
            )
            item_p1_alerts.append(msg)
            p1_alerts.append(P1Alert(symbol=sym, alert_type="PROHIBITED_ASSET", message=msg))
        if stock_breached and effective_asset_type == AssetType.EQUITY:
            if agg.weight_pct <= cal.winner_soft_cap_pct:
                msg = (
                    f"P1 单股超限告警 ({sym})：持仓权重 {agg.weight_pct}% 已超 "
                    f"{single_stock_cap_pct}% 买入硬上限（禁止继续加仓）；"
                    f"处于 {single_stock_cap_pct}%–{cal.winner_soft_cap_pct}% 赢家宽容带，"
                    "加州高税 Taxable 账户优先靠新资金稀释，勿盲目割税。"
                )
            else:
                msg = (
                    f"P1 单股超限告警 ({sym})：持仓权重 {agg.weight_pct}% 已突破 "
                    f"{cal.winner_soft_cap_pct}% 赢家漂移软上限，"
                    "建议结合税务批次评估分批锁利减仓。"
                )
            item_p1_alerts.append(msg)
            p1_alerts.append(P1Alert(symbol=sym, alert_type="SINGLE_STOCK_CAP", message=msg))
        if sector_breached and sector:
            sector_wt = ips_check.breached_sectors[sector]
            msg = f"P1 行业超限告警 ({sym} / {sector})：行业权重 {sector_wt}% 超过 IPS 上限。"
            item_p1_alerts.append(msg)
            p1_alerts.append(P1Alert(symbol=sym, alert_type="SECTOR_CAP", message=msg))

        # --- Branch A: Core / Prohibited ETFs ---
        if effective_asset_type != AssetType.EQUITY:
            if is_prohibited:
                etf_action = PDIAction.EXIT_REVIEW
                etf_priority = ResolutionPriority.P1
                etf_rule = "P1_PROHIBITED_ASSET"
                etf_note = item_p1_alerts[0]
                etf_evidence = ["命中 IPS 违禁品清单（0% 持仓红线）。"]
                etf_risks = ["高衰减杠杆或主题炒作 ETF，破坏 15 年复利底线。"]
                requires_challenge = True
            else:
                etf_action = PDIAction.HOLD
                etf_priority = ResolutionPriority.P3
                etf_rule = "P3_CORE_ETF_HOLD"
                etf_note = ""
                etf_evidence = [
                    "核心宽基 ETF 保护律：严禁因估值高估触发 Trim，"
                    "月度 $1,300 定投纯按欠配缺口路由。"
                ]
                etf_risks = list(item_p1_alerts) or ["常规市场系统性波动风险。"]
                requires_challenge = False

            rec = PDIRecommendation(
                symbol=sym,
                current_price=current_price,
                fundamentals_status=FundamentalsStatus.HEALTHY,
                portfolio_weight_pct=agg.weight_pct,
                action=etf_action,
                satellite_gate=None,
                p1_alerts=item_p1_alerts,
                resolution_priority=etf_priority,
                conflict_resolution_note=etf_note,
                evidence=etf_evidence,
                core_risks=etf_risks,
                confidence=ConfidenceLevel.HIGH,
                re_eval_trigger="月度定投或 5/25 再平衡带突破时复核。",
                requires_pre_trade_challenge=requires_challenge,
                rule_code=etf_rule,
                as_of=snapshot.as_of,
            )
            rec = _apply_overrides(
                rec, overrides, ref_date=ref_date, max_ttl=cal.max_override_ttl_days
            )
            recommendations.append(rec)
            continue

        # --- Branch B: Held Satellite Equities ---
        rec = _evaluate_satellite_symbol(
            sym=sym,
            current_price=current_price,
            weight_pct=agg.weight_pct,
            nlv=nlv,
            snapshot_as_of=snapshot.as_of,
            ref_date=ref_date,
            max_age=max_age,
            single_stock_cap_pct=single_stock_cap_pct,
            cal=cal,
            dossier=dossier,
            thesis=thesis,
            valuation=valuation,
            edgar=edgar,
            item_p1_alerts=item_p1_alerts,
            industries_map=industries_map,
            is_watchlist=False,
            overrides=overrides,
        )
        recommendations.append(rec)

    # --- Branch C: Unheld Watchlist Satellite Dossiers (PRD v1.8 Watchlist Vigil) ---
    for sym in sorted(dossiers_map.keys()):
        if sym in held_symbols or sym in etf_sleeve_symbols or sym in prohibited_set:
            continue
        dossier = dossiers_map[sym]
        if dossier.asset_track.strip().upper() != "SATELLITE_STOCK":
            continue
        wl_price = wl_prices_map.get(sym, Decimal("0"))
        rec = _evaluate_satellite_symbol(
            sym=sym,
            current_price=wl_price,
            weight_pct=Decimal("0.00"),
            nlv=nlv,
            snapshot_as_of=snapshot.as_of,
            ref_date=ref_date,
            max_age=max_age,
            single_stock_cap_pct=single_stock_cap_pct,
            cal=cal,
            dossier=dossier,
            thesis=theses_map.get(sym),
            valuation=val_map.get(sym),
            edgar=fundamentals_map.get(sym),
            item_p1_alerts=[],
            industries_map=industries_map,
            is_watchlist=True,
            overrides=overrides,
        )
        recommendations.append(rec)

    return PDIRunResult(
        as_of=snapshot.as_of,
        blocked_by_dq=False,
        ips_warnings=ips_check.warnings,
        p1_alerts=p1_alerts,
        drawdown_review_triggered=ips_check.drawdown_review_triggered,
        recommendations=recommendations,
    )


def _apply_overrides(
    rec: PDIRecommendation,
    overrides: list[ScopedOverride] | None,
    *,
    ref_date,
    max_ttl: int,
) -> PDIRecommendation:
    if not overrides:
        return rec
    from investment_agent.knowledge.overrides import evaluate_override_for_recommendation

    for ov in overrides:
        if ov.symbol != rec.symbol:
            continue
        ev = evaluate_override_for_recommendation(
            ov,
            rec,
            as_of_date=ref_date,
            max_ttl_days=max_ttl,
        )
        if ev.is_suppressed:
            return rec.model_copy(
                update={
                    "active_override_id": ev.override_id,
                    "override_status_note": ev.note,
                }
            )
        if ev.note:
            rec = rec.model_copy(update={"override_status_note": ev.note})
    return rec
