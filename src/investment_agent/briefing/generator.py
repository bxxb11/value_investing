"""Daily 06:00 PT briefing generator supporting No-Action and Decision-Card modes."""

from __future__ import annotations

from datetime import datetime
from html import escape

from pydantic import BaseModel

from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.diagnostics.formatter import format_diagnostics_markdown
from investment_agent.diagnostics.models import DiagnosticsReport
from investment_agent.models.domain import PortfolioSnapshot
from investment_agent.pdi.models import PDIAction, PDIRunResult
from investment_agent.strategy import (
    DCARoutingPlan,
    RebalanceReport,
    ShieldDeploymentPlan,
    ShieldRegime,
    format_shield_markdown,
    format_strategy_markdown,
)


class BriefingDocument(BaseModel):
    """Rendered daily briefing email payload."""

    as_of: datetime
    is_no_action: bool
    subject: str
    text_body: str
    html_body: str


def _render_shield_html(shield_plan: ShieldDeploymentPlan | None) -> str:
    if shield_plan is None:
        return ""
    m = shield_plan.macro_signals
    baa = f"{m.baa10y_spread_pct}%" if m.baa10y_spread_pct is not None else "N/A"
    vix = f"{m.vix}" if m.vix is not None else "N/A"
    dd = f"{m.benchmark_drawdown_pct}%" if m.benchmark_drawdown_pct is not None else "N/A"
    ecy = f"{m.ecy_pct}%" if m.ecy_pct is not None else "N/A"
    curve = f"{m.t10y2y_spread_pct}%" if m.t10y2y_spread_pct is not None else "N/A"

    if shield_plan.is_actionable_deployment:
        border = "#b71c1c" if shield_plan.regime == ShieldRegime.DEPLOY_T2 else "#e65100"
        bg = "#ffebee" if shield_plan.regime == ShieldRegime.DEPLOY_T2 else "#fff3e0"
        deploy_rows = "".join(
            f"<li><strong>{escape(ln.symbol)}</strong>: ${escape(str(ln.allocated_usd))} "
            f"(Actual {escape(str(ln.actual_pct))}% vs Target {escape(str(ln.target_pct))}%, "
            f"{escape(ln.regime_note)})</li>"
            for ln in shield_plan.deployment_lines
        )
        triggers_html = "".join(
            f"<li>{escape(c)}</li>" for c in shield_plan.triggered_conditions
        )
        return (
            f'<div style="border-left:4px solid {border};background:{bg};padding:12px 14px;'
            f'margin:12px 0;">'
            f'<h3 style="margin:0 0 6px 0;color:{border};">'
            f"SHIELD DEPLOY ALERT ({escape(shield_plan.regime.value)})</h3>"
            f"<p><strong>{escape(shield_plan.headline)}</strong></p>"
            f"<p>BAA10Y: <strong>{escape(baa)}</strong> | VIX: <strong>{escape(vix)}</strong> | "
            f"{escape(m.benchmark_symbol)} DD: <strong>{escape(dd)}</strong> | "
            f"ECY: <strong>{escape(ecy)}</strong> | T10Y2Y: {escape(curve)}</p>"
            f"<ul>{triggers_html}</ul>"
            f"<p><strong>Recommended SGOV Deployment "
            f"(${escape(str(shield_plan.recommended_deploy_usd))} | RECOMMEND_ONLY):</strong></p>"
            f"<ul>{deploy_rows}</ul>"
            "</div>"
        )

    return (
        '<div style="border-left:4px solid #1565c0;background:#f5f9ff;padding:10px 12px;'
        'margin:10px 0;">'
        f'<h4 style="margin:0 0 4px 0;color:#1565c0;">'
        f"Macro Tri-Factor Shield ({escape(shield_plan.regime.value)})</h4>"
        f"<p style=\"margin:0 0 4px 0;\">{escape(shield_plan.headline)}</p>"
        f"<p style=\"margin:0;font-size:0.92em;\">BAA10Y: <strong>{escape(baa)}</strong> | "
        f"VIX: <strong>{escape(vix)}</strong> | {escape(m.benchmark_symbol)} DD: "
        f"<strong>{escape(dd)}</strong> | ECY: <strong>{escape(ecy)}</strong> | "
        f"T10Y2Y: {escape(curve)} | Shield: {escape(str(shield_plan.shield_actual_pct))}% "
        f"(Target {escape(str(shield_plan.shield_target_pct))}%)</p>"
        "</div>"
    )


def _render_strategy_html(
    dca_plan: DCARoutingPlan | None,
    rebalance: RebalanceReport | None,
) -> str:
    if dca_plan is None or rebalance is None:
        return ""
    dca_rows = "".join(
        f"<li><strong>{escape(ln.symbol)}</strong>: ${escape(str(ln.allocated_usd))} "
        f"(Actual {escape(str(ln.actual_pct))}% vs Target {escape(str(ln.target_pct))}%, "
        f"{escape(ln.regime_note)})</li>"
        for ln in dca_plan.lines
    )
    alerts = (
        "<ul>" + "".join(f"<li>{escape(a)}</li>" for a in rebalance.action_items) + "</ul>"
        if rebalance.action_items
        else "<p>All sleeves within 5/25 tolerance bands.</p>"
    )
    return (
        f"<h3>Step A DCA Routing (${escape(str(dca_plan.total_amount_usd))} | "
        f"Preset: {escape(dca_plan.active_preset)})</h3>"
        f"<ul>{dca_rows}</ul>"
        f"<h4>5/25 Rebalance &amp; Guardrail Check</h4>"
        f"{alerts}"
    )


def generate_daily_briefing(
    snapshot: PortfolioSnapshot,
    pdi_result: PDIRunResult,
    constitution: InvestmentConstitution,
    *,
    diagnostics: DiagnosticsReport | None = None,
    dca_plan: DCARoutingPlan | None = None,
    rebalance_report: RebalanceReport | None = None,
    shield_plan: ShieldDeploymentPlan | None = None,
) -> BriefingDocument:
    """Render a low-friction daily briefing following PRD §3.2, §7.1 & Scheme 5+3."""
    date_label = snapshot.as_of.date().isoformat()
    active_brokers = ", ".join(constitution.confirmed_baseline.active_brokers)
    basis_str = ", ".join(
        f"{broker}={dt}" for broker, dt in sorted(snapshot.broker_basis_dates.items())
    )
    effective_shield = (
        shield_plan
        if shield_plan is not None
        else (dca_plan.shield_plan if dca_plan is not None else None)
    )

    if pdi_result.blocked_by_dq:
        subject = f"[ACTION BLOCKED - P0 Data Quality] Portfolio Briefing ({date_label})"
        reasons = "\n".join(f"- {r}" for r in pdi_result.dq_block_reasons)
        text_body = (
            f"Personal Investment Agent — Daily Briefing ({date_label})\n"
            f"Active Brokers: {active_brokers} | Portfolio Basis Dates: {basis_str}\n\n"
            "P0 DATA QUALITY GATE BLOCKED FORMAL RECOMMENDATIONS:\n"
            f"{reasons}\n\n"
            "Please re-export broker CSVs or refresh market prices before acting."
        )
        html_reasons = "".join(f"<li>{escape(r)}</li>" for r in pdi_result.dq_block_reasons)
        html_body = (
            f"<h2>Portfolio Briefing ({escape(date_label)}) — P0 Data Quality Blocked</h2>"
            f"<p><strong>Active Brokers:</strong> {escape(active_brokers)} | "
            f"<strong>Basis Dates:</strong> {escape(basis_str)}</p>"
            f"<ul>{html_reasons}</ul>"
        )
        return BriefingDocument(
            as_of=snapshot.as_of,
            is_no_action=False,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
        )

    actionable = [
        rec
        for rec in pdi_result.recommendations
        if rec.action in {PDIAction.STRONG_BUY, PDIAction.TRIM, PDIAction.EXIT_REVIEW}
        or rec.conflict_resolution_note
    ]
    shield_triggered = bool(effective_shield and effective_shield.is_actionable_deployment)
    is_no_action = (
        not actionable
        and not pdi_result.ips_warnings
        and not pdi_result.drawdown_review_triggered
        and not shield_triggered
    )

    strategy_block = (
        f"\n\n{format_strategy_markdown(dca_plan, rebalance_report, shield_plan=effective_shield)}"
        if (dca_plan is not None and rebalance_report is not None)
        else (f"\n\n{format_shield_markdown(effective_shield)}" if effective_shield else "")
    )
    shield_html = _render_shield_html(effective_shield)
    strategy_html = _render_strategy_html(dca_plan, rebalance_report)

    if is_no_action:
        dca_amt = constitution.get_parameter_decimal("dca_amount_usd")
        dca_freq = constitution.parameters["dca_frequency"].value
        subject = f"[No Action Required] Portfolio Healthy — {date_label}"
        diag_block = f"\n\n{format_diagnostics_markdown(diagnostics)}" if diagnostics else ""
        text_body = (
            f"No Action Required — 组合健康，维持既定 DCA 计划 (${dca_amt}/{dca_freq}).\n"
            f"Net Liquidation Value: ${snapshot.net_liquidation_value} | "
            f"Cash: ${snapshot.total_cash}\n"
            f"Active Brokers: {active_brokers} | Basis Dates: {basis_str} | "
            f"Data Quality: {snapshot.dq_report.status.value}"
            f"{strategy_block}"
            f"{diag_block}"
        )
        diag_html = (
            "<h3>Watchlist &amp; Holdings Diagnostics</h3><ul>"
            + "".join(f"<li>{escape(d.summary)}</li>" for d in diagnostics.diagnostics)
            + "</ul>"
            if diagnostics
            else ""
        )
        html_body = (
            f"<p><strong>No Action Required</strong> — 组合健康，维持既定 DCA 计划 "
            f"(${escape(str(dca_amt))}/{escape(str(dca_freq))}).</p>"
            f"<p>NLV: <strong>${escape(str(snapshot.net_liquidation_value))}</strong> | "
            f"Cash: ${escape(str(snapshot.total_cash))} | "
            f"Basis: {escape(basis_str)}</p>"
            f"{shield_html}"
            f"{strategy_html}"
            f"{diag_html}"
        )
        return BriefingDocument(
            as_of=snapshot.as_of,
            is_no_action=True,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
        )

    if shield_triggered and effective_shield is not None:
        tier_tag = "T2" if effective_shield.regime == ShieldRegime.DEPLOY_T2 else "T1"
        subject = f"[SHIELD DEPLOY {tier_tag}] Portfolio Briefing — {date_label}"
    else:
        subject = f"[Decision Card] Portfolio Briefing — {date_label}"
    lines = [
        f"Personal Investment Agent — Daily Briefing ({date_label})",
        f"Execution Mode: {constitution.execution_mode} (Recommend Only)",
        f"Active Brokers: {active_brokers} | Basis Dates: {basis_str}",
        f"Net Liquidation Value: ${snapshot.net_liquidation_value} | Cash: ${snapshot.total_cash}",
        "",
    ]
    if shield_triggered and effective_shield is not None:
        lines.append(f"*** {effective_shield.headline} ***")
        lines.append("")
    if pdi_result.ips_warnings:
        lines.append("IPS & Risk Alerts:")
        lines.extend(f"- {w}" for w in pdi_result.ips_warnings)
        lines.append("")

    lines.append("Decision Cards:")
    html_cards: list[str] = []
    for rec in pdi_result.recommendations:
        card_lines = [
            f"* {rec.symbol}: {rec.action.value} [{rec.resolution_priority.value}] "
            f"(Price=${rec.current_price}, Weight={rec.portfolio_weight_pct}%, "
            f"MoS={rec.margin_of_safety_pct}%)",
            f"  Anchors: Bear=${rec.bear_value} / Base=${rec.base_value} / Bull=${rec.bull_value}",
            f"  Fundamentals: {rec.fundamentals_status.value} | Sentiment: {rec.sentiment.value} | "
            f"Confidence: {rec.confidence.value}",
        ]
        if rec.conflict_resolution_note:
            card_lines.append(f"  Conflict Resolution: {rec.conflict_resolution_note}")
        card_lines.append("  Evidence: " + "; ".join(rec.evidence))
        card_lines.append("  Risks: " + "; ".join(rec.core_risks))
        card_lines.append(f"  Re-eval Trigger: {rec.re_eval_trigger}")
        card_lines.append(
            "  Respond: [executed_and_recorded] | [deferred_with_reminder] | [rejected_with_reason]"
        )
        lines.extend(card_lines)
        lines.append("")

        html_cards.append(
            "<li>"
            f"<strong>{escape(rec.symbol)}: {escape(rec.action.value)}</strong> "
            f"[{escape(rec.resolution_priority.value)}] — Price ${escape(str(rec.current_price))}, "
            f"Weight {escape(str(rec.portfolio_weight_pct))}%"
            + (
                f"<br/><em>{escape(rec.conflict_resolution_note)}</em>"
                if rec.conflict_resolution_note
                else ""
            )
            + "</li>"
        )

    if strategy_block:
        lines.append(strategy_block.strip())
        lines.append("")
    if diagnostics:
        lines.append(format_diagnostics_markdown(diagnostics))

    text_body = "\n".join(lines).strip()
    diag_html = (
        "<h3>Watchlist &amp; Holdings Diagnostics</h3><ul>"
        + "".join(f"<li>{escape(d.summary)}</li>" for d in diagnostics.diagnostics)
        + "</ul>"
        if diagnostics
        else ""
    )
    html_body = (
        f"<h2>Portfolio Briefing ({escape(date_label)})</h2>"
        f"<p><strong>NLV:</strong> ${escape(str(snapshot.net_liquidation_value))} | "
        f"<strong>Cash:</strong> ${escape(str(snapshot.total_cash))} | "
        f"<strong>Basis:</strong> {escape(basis_str)}</p>"
        f"{shield_html}"
        f"{strategy_html}"
        f"<ul>{''.join(html_cards)}</ul>"
        f"{diag_html}"
    )
    return BriefingDocument(
        as_of=snapshot.as_of,
        is_no_action=False,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )
