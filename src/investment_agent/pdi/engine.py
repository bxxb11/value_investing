"""Deterministic P0-P2 + 4-State Satellite Gate engine (PRD v1.6)."""

from __future__ import annotations

from decimal import Decimal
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
    from investment_agent.knowledge.models import DossierSummary, ScopedOverride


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
) -> PDIRunResult:
    """Evaluate holdings under PRD v1.6 deterministic rules.

    - P0: Data Quality Gate blocks all formal recommendations on critical anomalies.
    - P1: Single-stock > 15%, sector cap, cash floor, and prohibited assets emit
      independent P1Alert banners (never overwriting satellite circuit breakers).
    - Core ETFs: Never Trim on valuation; DCA follows pure underweight deficit.
    - Satellite Equities: Completely replaced by 4 locked enum states:
        1. CIRCUIT_BREAKER_HOLD (SEC Form 12b-25 or Dossier qualitative circuit breaker)
        2. GRAY_DATA_MISSING (missing/stale dossier or missing buy_zone_price; ends default HEALTHY)
        3. YELLOW_ANTI_FOMO (valid dossier, current_price >= buy_zone_price)
        4. GREEN_BUY_ZONE (valid dossier, current_price < buy_zone_price)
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
    dossiers_map = {k.upper(): v for k, v in (dossiers or {}).items()}
    theses_map = {k.upper(): v for k, v in (theses or {}).items()}
    val_map = {k.upper(): v for k, v in (valuations or {}).items()}
    sectors_map = {k.upper(): v for k, v in (sector_by_symbol or {}).items()}
    fundamentals_map = {k.upper(): v for k, v in (fundamentals_by_symbol or {}).items()}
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
    for agg in snapshot.aggregated_positions:
        sym = agg.symbol.upper()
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
            msg = (
                f"P1 单股超限告警 ({sym})：持仓权重 {agg.weight_pct}% 超过 IPS 15% 上限，"
                "禁止继续加仓并评估分批减仓。"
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

        # --- Branch B: Satellite Equities (Locked 4-State Gate, PRD v1.6.1) ---
        evidence: list[str] = []
        risks: list[str] = list(item_p1_alerts)
        cb_reasons: list[str] = []
        pending_unfreeze: list[str] = []
        missing_reasons: list[str] = []
        yellow_reasons: list[str] = []
        pct_confidence = ""

        # 1. Automated SEC EDGAR Form 12b-25 late-filing check (highest-priority circuit breaker)
        if edgar is not None and (edgar.has_12b25_late_filing or edgar.form_12b25_alerts):
            cb_reasons.extend(
                edgar.form_12b25_alerts or ["SEC EDGAR 检测到 Form 12b-25 延迟财报披露"]
            )
        if edgar is not None and edgar.hard_red_flags:
            risks.extend(edgar.hard_red_flags)

        # 2. Dossier Frontmatter Contract check (PRD v1.6.1 / Skill v1.2.1)
        if dossier is not None:
            effective_status = _map_dossier_status(dossier.status)
            buy_zone_price = dossier.buy_zone_price
            reviewed_date = dossier.last_reviewed
            pct_confidence = dossier.percentile_confidence.strip().upper() or "MISSING"
            if dossier.circuit_breaker_flags:
                cb_reasons.extend(dossier.circuit_breaker_flags)
            if dossier.pending_unfreeze_conditions:
                pending_unfreeze = [c.condition for c in dossier.pending_unfreeze_conditions]
                cb_reasons.append(
                    "存在未解除的对称解封条件：" + "；".join(pending_unfreeze)
                )
            if (
                effective_status == FundamentalsStatus.INVALIDATED
                or dossier.research_signal == "CIRCUIT_BREAKER_HOLD"
            ):
                cb_reasons.append("标的档案标记为 CIRCUIT_BREAKER_HOLD / INVALIDATED")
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
                cb_reasons.append("ThesisRecord 状态为 INVALIDATED（核心投资逻辑已证伪）")
            if thesis.kill_criteria:
                risks.extend(thesis.kill_criteria)
        else:
            effective_status = FundamentalsStatus.UNKNOWN
            buy_zone_price = None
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
            elif buy_zone_price is None or buy_zone_price <= Decimal("0"):
                missing_reasons.append("档案缺少 buy_zone_price（动态窗口 30% 分位对应买入价）")
        if current_price <= Decimal("0"):
            missing_reasons.append("缺少当前实时市价")

        # Strict 1->4 priority (PRD v1.6.1):
        # 1. CIRCUIT_BREAKER_HOLD > 2. GRAY_DATA_MISSING > 3. YELLOW_ANTI_FOMO > 4. GREEN_BUY_ZONE
        assumptions_stale = bool(missing_reasons)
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
        elif missing_reasons:
            gate = SatelliteGateStatus.GRAY_DATA_MISSING
            priority = ResolutionPriority.P2
            rule_code = "NODE3_GRAY_DATA_MISSING"
            confidence = ConfidenceLevel.LOW
            conflict_note = "缺一手数据或档案过期，拒绝亮灯：" + "；".join(missing_reasons)
            risks.extend(missing_reasons)
            re_eval = f"请运行 AI Skill v1.2.1 体检并更新 knowledge/dossiers/{sym}.md。"
            requires_challenge = True
        elif yellow_reasons or (buy_zone_price is not None and current_price >= buy_zone_price):
            gate = SatelliteGateStatus.YELLOW_ANTI_FOMO
            priority = ResolutionPriority.P3
            rule_code = "NODE3_YELLOW_ANTI_FOMO"
            confidence = (
                ConfidenceLevel.MEDIUM if pct_confidence == "LOW" else ConfidenceLevel.HIGH
            )
            if buy_zone_price is not None and current_price >= buy_zone_price:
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

        rec = PDIRecommendation(
            symbol=sym,
            current_price=current_price,
            bear_value=valuation.bear_value if valuation else None,
            base_value=valuation.base_value if valuation else None,
            bull_value=valuation.bull_value if valuation else None,
            buy_zone_price=buy_zone_price,
            percentile_confidence=pct_confidence,
            fundamentals_status=effective_status,
            portfolio_weight_pct=agg.weight_pct,
            action=None,
            satellite_gate=gate,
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
            as_of=snapshot.as_of,
        )
        rec = _apply_overrides(rec, overrides, ref_date=ref_date, max_ttl=cal.max_override_ttl_days)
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
