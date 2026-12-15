"""Deterministic P0-P4 Portfolio Decision Intelligence engine (PRD §4.2)."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from investment_agent.analytics.metrics import evaluate_ips_constraints
from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.data_sources.sec_edgar import FundamentalSummary
from investment_agent.diagnostics.models import (
    DiagnosticsReport,
    TechnicalRegime,
    TickerDiagnostic,
    ValuationRegime,
)
from investment_agent.models.domain import AssetType, PortfolioSnapshot
from investment_agent.pdi.models import (
    ConfidenceLevel,
    FundamentalsStatus,
    PDIAction,
    PDIRecommendation,
    PDIRunResult,
    ResolutionPriority,
    SentimentSignal,
    ThesisRecord,
    ValuationAnchor,
)

if TYPE_CHECKING:
    from investment_agent.knowledge.models import ScopedOverride


def evaluate_portfolio_decisions(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    *,
    theses: dict[str, ThesisRecord] | None = None,
    valuations: dict[str, ValuationAnchor] | None = None,
    sector_by_symbol: dict[str, str] | None = None,
    sentiments: dict[str, SentimentSignal] | None = None,
    peak_nlv: Decimal | None = None,
    diagnostics: DiagnosticsReport | None = None,
    fundamentals_by_symbol: dict[str, FundamentalSummary] | None = None,
    max_thesis_age_days: int = 120,
    overrides: list[ScopedOverride] | None = None,
) -> PDIRunResult:
    """Evaluate holdings using strict P0 -> P1 -> P2 -> P3 -> P4 deterministic priority."""
    # P0: Data Quality Gate — blocks ALL formal recommendations when critical anomalies exist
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
    theses_map = {k.upper(): v for k, v in (theses or {}).items()}
    val_map = {k.upper(): v for k, v in (valuations or {}).items()}
    sent_map = {k.upper(): v for k, v in (sentiments or {}).items()}
    sectors_map = {k.upper(): v for k, v in (sector_by_symbol or {}).items()}
    fundamentals_map = {k.upper(): v for k, v in (fundamentals_by_symbol or {}).items()}
    diag_map: dict[str, TickerDiagnostic] = (
        {d.symbol.upper(): d for d in diagnostics.diagnostics} if diagnostics else {}
    )
    prohibited_set: set[str] = (
        constitution.allocation_strategy.prohibited_set()
        if constitution.allocation_strategy is not None
        else set()
    )
    ref_date = snapshot.as_of.date()

    recommendations: list[PDIRecommendation] = []
    for agg in snapshot.aggregated_positions:
        sym = agg.symbol.upper()
        current_price = agg.market_price or Decimal("0")
        has_thesis = sym in theses_map
        thesis = theses_map.get(sym, ThesisRecord(symbol=sym, status=FundamentalsStatus.HEALTHY))
        valuation = val_map.get(sym)
        diag = diag_map.get(sym)
        edgar = fundamentals_map.get(sym)
        sentiment = sent_map.get(sym, SentimentSignal.UNAVAILABLE)
        if sentiment == SentimentSignal.UNAVAILABLE and diag is not None:
            if diag.technicals.technical_regime in {
                TechnicalRegime.OVERSOLD,
                TechnicalRegime.WEAK,
            }:
                sentiment = SentimentSignal.BEARISH
            elif diag.technicals.technical_regime in {
                TechnicalRegime.OVERBOUGHT,
                TechnicalRegime.STRONG,
            }:
                sentiment = SentimentSignal.BULLISH
            else:
                sentiment = SentimentSignal.NEUTRAL
        sector = sectors_map.get(sym)

        evidence: list[str] = []
        risks: list[str] = list(thesis.kill_criteria)
        mos_pct: Decimal | None = None
        conflict_note = ""
        rule_code = ""

        # Compute P3 base valuation signal first so we know whether P1/P2 overrode it
        if valuation is None and diag is not None and (
            diag.valuation.valuation_regime != ValuationRegime.UNKNOWN
        ):
            v = diag.valuation
            if v.valuation_regime == ValuationRegime.UNDERVALUED:
                p5 = v.pe_5y.percentile if v.pe_5y else None
                if p5 is not None and p5 <= cal.p3_strong_buy_pe_5y_pct:
                    p3_action = PDIAction.STRONG_BUY
                    rule_code = "P3_UNDERVALUED_PE"
                else:
                    p3_action = PDIAction.ACCUMULATE
                    rule_code = "P3_UNDERVALUED_ACCUMULATE"
            elif v.valuation_regime == ValuationRegime.OVERVALUED:
                p3_action = PDIAction.TRIM
                rule_code = "P3_OVERVALUED_PE"
            else:
                p3_action = (
                    PDIAction.ACCUMULATE if agg.asset_type == AssetType.ETF else PDIAction.HOLD
                )
                rule_code = "P3_FAIR_DCA" if agg.asset_type == AssetType.ETF else "P3_FAIR_HOLD"
            confidence = ConfidenceLevel(diag.confidence.value)
            evidence.append(
                f"Dynamic P3 Valuation ({v.valuation_regime.value}): "
                f"TTM P/E={v.trailing_pe}, Fwd P/E={v.forward_pe}, 名义 ERP (^TNX)={v.erp_pct}%."
            )
            re_eval = "Re-evaluate on next daily diagnostics refresh or 5Y/10Y P/E regime shift."
        elif valuation is None:
            p3_action = PDIAction.HOLD
            rule_code = "P3_UNANCHORED_HOLD"
            confidence = ConfidenceLevel.LOW
            evidence.append("Valuation anchor not yet configured; defaulting to Hold.")
            re_eval = "Set Bear/Base/Bull valuation anchor in companion sheet or YAML."
        else:
            if valuation.base_value > Decimal("0") and current_price > Decimal("0"):
                mos_pct = (
                    ((valuation.base_value - current_price) / valuation.base_value) * Decimal("100")
                ).quantize(Decimal("0.01"))
            if current_price <= valuation.bear_value:
                p3_action = PDIAction.STRONG_BUY
                rule_code = "P3_ANCHOR_BELOW_BEAR"
            elif current_price <= valuation.base_value:
                p3_action = PDIAction.ACCUMULATE
                rule_code = "P3_ANCHOR_BELOW_BASE"
            elif current_price <= valuation.bull_value:
                p3_action = PDIAction.HOLD
                rule_code = "P3_ANCHOR_FAIR"
            else:
                p3_action = PDIAction.TRIM
                rule_code = "P3_ANCHOR_ABOVE_BULL"

            confidence = (
                ConfidenceLevel.LOW if valuation.assumptions_stale else ConfidenceLevel.HIGH
            )
            evidence.append(
                f"Price ${current_price} vs Bear/Base/Bull "
                f"${valuation.bear_value}/${valuation.base_value}/${valuation.bull_value} "
                f"(MoS={mos_pct}%)."
            )
            re_eval = (
                f"Re-evaluate if price crosses Bear (${valuation.bear_value}) or "
                f"Bull (${valuation.bull_value}) or next quarterly earnings."
            )

        action = p3_action
        priority = ResolutionPriority.P3
        effective_status = thesis.status

        # P3 Core ETF protection (PRD v1.4 §6.1): never Trim a core ETF solely on P/E multiples
        if (
            agg.asset_type == AssetType.ETF
            and sym not in prohibited_set
            and p3_action == PDIAction.TRIM
        ):
            action = PDIAction.HOLD
            rule_code = "P3_CORE_ETF_PROTECTION"
            conflict_note = (
                f"Core ETF P3 protection: {sym} high valuation reduces monthly DCA multiplier "
                f"to {cal.dca_overvalued_multiplier}x instead of triggering a taxable Trim."
            )

        # P2: Pragmatic Equity Vigil (Code Audit #3) — ThesisRecord freshness + SEC EDGAR filings
        assumptions_stale = bool(valuation is not None and valuation.assumptions_stale)
        p2_stale_reasons: list[str] = []
        edgar_red_flags: list[str] = []

        if agg.asset_type == AssetType.EQUITY:
            reviewed_date = (thesis.last_reviewed or thesis.as_of) if has_thesis else None
            if not has_thesis:
                p2_stale_reasons.append("missing ThesisRecord")
            elif reviewed_date is None:
                p2_stale_reasons.append("ThesisRecord missing last_reviewed/as_of date")
            else:
                age_days = (ref_date - reviewed_date).days
                if age_days > max_thesis_age_days:
                    p2_stale_reasons.append(
                        f"ThesisRecord last_reviewed {reviewed_date.isoformat()} "
                        f"is {age_days}d old (> {max_thesis_age_days}d)"
                    )
                if (
                    edgar is not None
                    and edgar.filed_date is not None
                    and reviewed_date < edgar.filed_date
                ):
                    p2_stale_reasons.append(
                        f"ThesisRecord ({reviewed_date.isoformat()}) predates latest SEC "
                        f"{edgar.filing_form or 'filing'} ({edgar.filed_date.isoformat()})"
                    )
            if edgar is not None and edgar.stale:
                filed_str = edgar.filed_date.isoformat() if edgar.filed_date else "unknown"
                p2_stale_reasons.append(f"SEC EDGAR filing stale (last filed {filed_str})")
            if edgar is not None and edgar.hard_red_flags:
                edgar_red_flags.extend(edgar.hard_red_flags)

        if p2_stale_reasons:
            assumptions_stale = True
            confidence = ConfidenceLevel.LOW
            risks.append("P2 Staleness check: " + "; ".join(p2_stale_reasons) + ".")

        if edgar_red_flags:
            if effective_status == FundamentalsStatus.HEALTHY:
                effective_status = FundamentalsStatus.WATCH
            risks.extend(edgar_red_flags)
            risks.append(
                "触发 5 格体检卡复核提醒：核验赚钱引擎（营收/FCF）、护城河、"
                "资产负债安全垫、估值锚与 Kill Criteria。"
            )

        # P2: Fundamental thesis validity, hard red flags & stale assumptions (PRD §4.2 & §5.2)
        if effective_status in {FundamentalsStatus.INVALIDATED, FundamentalsStatus.DETERIORATING}:
            if effective_status == FundamentalsStatus.INVALIDATED:
                action = PDIAction.EXIT_REVIEW
                priority = ResolutionPriority.P2
                rule_code = "P2_THESIS_INVALIDATED"
                conflict_note = (
                    f"P2 Fundamental override: thesis invalidated; blocked {p3_action.value} "
                    "and forced Exit / Review regardless of valuation."
                )
            elif p3_action in {PDIAction.STRONG_BUY, PDIAction.ACCUMULATE}:
                action = PDIAction.HOLD
                priority = ResolutionPriority.P2
                rule_code = "P2_FUNDAMENTALS_DETERIORATING"
                conflict_note = (
                    "P2 Fundamental guardrail: deteriorating fundamentals "
                    f"blocked {p3_action.value}."
                )
            risks.append(f"Fundamentals status is {effective_status.value}.")
        elif edgar_red_flags or assumptions_stale:
            if edgar_red_flags and effective_status == FundamentalsStatus.WATCH:
                priority = ResolutionPriority.P2
                rule_code = "P2_SEC_EDGAR_WATCH"
                if action == PDIAction.STRONG_BUY:
                    action = PDIAction.ACCUMULATE
                    conflict_note = (
                        "P2 SEC EDGAR red-flag vigil: downgraded fundamentals to WATCH and "
                        "capped Strong Buy to Accumulate pending 5-card thesis checkup."
                    )
                elif not conflict_note:
                    conflict_note = (
                        "P2 SEC EDGAR red-flag vigil: downgraded fundamentals to WATCH; "
                        "complete 5-card thesis checkup before adding."
                    )
            elif assumptions_stale and action == PDIAction.STRONG_BUY:
                action = PDIAction.ACCUMULATE
                priority = ResolutionPriority.P2
                rule_code = "P2_ASSUMPTIONS_STALE"
                detail = (
                    "; ".join(p2_stale_reasons)
                    if p2_stale_reasons
                    else "valuation assumptions are stale"
                )
                conflict_note = (
                    f"P2 Staleness guardrail (PRD §5.2): {detail}; "
                    "capped Strong Buy to Accumulate until thesis/financials refresh."
                )
            if valuation is not None and valuation.assumptions_stale:
                risks.append("Valuation based on historical/stale assumptions.")

        # P1: Hard IPS constraints (prohibited assets, single-stock cap, sector cap, cash floor)
        stock_breached = sym in ips_check.breached_single_stocks
        sector_breached = bool(sector and sector in ips_check.breached_sectors)
        cash_breached = ips_check.cash_floor_breached

        if sym in prohibited_set:
            action = PDIAction.EXIT_REVIEW
            priority = ResolutionPriority.P1
            rule_code = "P1_PROHIBITED_ASSET"
            conflict_note = (
                f"P1 Prohibited asset ({sym}): zero-allocation policy for leveraged/thematic "
                "decay ETFs; evaluate tax-aware exit."
            )
            risks.append("Prohibited high-decay or thematic-hype ETF under IPS v1.1.")
        elif (stock_breached or sector_breached or cash_breached) and action in {
            PDIAction.STRONG_BUY,
            PDIAction.ACCUMULATE,
        }:
            reasons: list[str] = []
            if stock_breached and agg.asset_type == AssetType.EQUITY:
                reasons.append(f"single-stock weight {agg.weight_pct}% exceeds IPS cap")
            if sector_breached and sector:
                sector_wt = ips_check.breached_sectors[sector]
                reasons.append(f"sector '{sector}' weight {sector_wt}% exceeds IPS cap")
            if cash_breached:
                reasons.append(
                    f"investable cash {ips_check.concentration.investable_cash_pct}% below floor"
                )
            if reasons:
                pre_p1_action = action
                action = PDIAction.HOLD
                priority = ResolutionPriority.P1
                rule_code = (
                    "P1_SINGLE_STOCK_CAP"
                    if stock_breached
                    else ("P1_SECTOR_CAP" if sector_breached else "P1_CASH_FLOOR")
                )
                conflict_note = (
                    f"P1 IPS veto: downgraded {pre_p1_action.value} to Hold because "
                    + "; ".join(reasons)
                    + "."
                )
                risks.extend(reasons)
        elif (
            stock_breached
            and action != PDIAction.EXIT_REVIEW
            and action in {PDIAction.HOLD, PDIAction.TRIM}
        ):
            action = PDIAction.TRIM
            priority = ResolutionPriority.P1
            rule_code = "P1_SINGLE_STOCK_CAP"
            conflict_note = (
                f"P1 Concentration trim signal: {sym} weight {agg.weight_pct}% exceeds IPS cap."
            )

        # P4: Auxiliary sentiment — never overrides P1-P3; informs Pre-Trade Challenge & pacing
        requires_challenge = bool(edgar_red_flags) or action in {
            PDIAction.STRONG_BUY,
            PDIAction.TRIM,
            PDIAction.EXIT_REVIEW,
        }
        if sentiment == SentimentSignal.BULLISH and action in {
            PDIAction.STRONG_BUY,
            PDIAction.ACCUMULATE,
        }:
            requires_challenge = True
            evidence.append(
                "P4 Sentiment note: bullish momentum — verify thesis discipline against FOMO."
            )
        elif sentiment == SentimentSignal.BEARISH and action in {
            PDIAction.HOLD,
            PDIAction.TRIM,
            PDIAction.EXIT_REVIEW,
        }:
            requires_challenge = True
            evidence.append(
                "P4 Sentiment note: bearish sentiment — separate price panic from thesis drift."
            )

        rec = PDIRecommendation(
            symbol=sym,
            current_price=current_price,
            bear_value=valuation.bear_value if valuation else None,
            base_value=valuation.base_value if valuation else None,
            bull_value=valuation.bull_value if valuation else None,
            margin_of_safety_pct=mos_pct,
            fundamentals_status=effective_status,
            sentiment=sentiment,
            portfolio_weight_pct=agg.weight_pct,
            action=action,
            resolution_priority=priority,
            conflict_resolution_note=conflict_note,
            evidence=evidence,
            core_risks=risks or ["No material risks logged; verify quarterly filings."],
            confidence=confidence,
            re_eval_trigger=re_eval,
            requires_pre_trade_challenge=requires_challenge,
            assumptions_stale=assumptions_stale,
            rule_code=rule_code,
            as_of=snapshot.as_of,
        )

        # Read-only ScopedOverride evaluation: never alters objective P0-P4 action
        if overrides:
            from investment_agent.knowledge.overrides import evaluate_override_for_recommendation

            for ov in overrides:
                if ov.symbol != sym:
                    continue
                ev = evaluate_override_for_recommendation(
                    ov,
                    rec,
                    as_of_date=ref_date,
                    max_ttl_days=cal.max_override_ttl_days,
                )
                if ev.is_suppressed:
                    rec = rec.model_copy(
                        update={
                            "active_override_id": ev.override_id,
                            "override_status_note": ev.note,
                        }
                    )
                    break
                if ev.note:
                    rec = rec.model_copy(update={"override_status_note": ev.note})

        recommendations.append(rec)

    return PDIRunResult(
        as_of=snapshot.as_of,
        blocked_by_dq=False,
        ips_warnings=ips_check.warnings,
        drawdown_review_triggered=ips_check.drawdown_review_triggered,
        recommendations=recommendations,
    )
