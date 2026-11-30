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
    format_strategy_markdown,
)


class BriefingDocument(BaseModel):
    """Rendered daily briefing email payload."""

    as_of: datetime
    is_no_action: bool
    subject: str
    text_body: str
    html_body: str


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
) -> BriefingDocument:
    """Render a low-friction daily briefing following PRD §3.2 & §7.1."""
    date_label = snapshot.as_of.date().isoformat()
    active_brokers = ", ".join(constitution.confirmed_baseline.active_brokers)
    basis_str = ", ".join(
        f"{broker}={dt}" for broker, dt in sorted(snapshot.broker_basis_dates.items())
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
    is_no_action = (
        not actionable and not pdi_result.ips_warnings and not pdi_result.drawdown_review_triggered
    )

    strategy_block = (
        f"\n\n{format_strategy_markdown(dca_plan, rebalance_report)}"
        if (dca_plan is not None and rebalance_report is not None)
        else ""
    )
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

    subject = f"[Decision Card] Portfolio Briefing — {date_label}"
    lines = [
        f"Personal Investment Agent — Daily Briefing ({date_label})",
        f"Execution Mode: {constitution.execution_mode} (Recommend Only)",
        f"Active Brokers: {active_brokers} | Basis Dates: {basis_str}",
        f"Net Liquidation Value: ${snapshot.net_liquidation_value} | Cash: ${snapshot.total_cash}",
        "",
    ]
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
