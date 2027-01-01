"""Daily 06:00 PT briefing generator — 30-second executive scan edition.

Renders a mobile-friendly Chinese modern-card HTML email (plus clean plain-text
fallback) with 3-tier smart subject lines, Top-5 + 4 Core ETF noise filtering,
52W Drawdown SGOV Shield ladder summary, monthly DCA routing, structural progress
bars, and pending deferred decision reminders.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from html import escape
from typing import TYPE_CHECKING

from pydantic import BaseModel

from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.decisions.journal import DecisionLog, DecisionState
from investment_agent.models.domain import (
    AccountType,
    CashBalance,
    PortfolioSnapshot,
    Position,
)
from investment_agent.pdi.models import (
    PDIAction,
    PDIRecommendation,
    PDIRunResult,
    SatelliteGateStatus,
)
from investment_agent.portfolio.snapshot import split_non_decision_from_snapshot
from investment_agent.quality.gate import find_stale_broker_snapshots
from investment_agent.strategy import (
    DCARoutingPlan,
    IndexValuationSnapshot,
    RebalanceReport,
    ShieldDeploymentPlan,
    ShieldRegime,
    format_shield_markdown,
    format_strategy_markdown,
)

if TYPE_CHECKING:
    from investment_agent.knowledge.models import KnowledgeContext
    from investment_agent.tax.models import RobinhoodTaxReport


class BriefingDocument(BaseModel):
    """Rendered daily briefing email payload."""

    as_of: datetime
    is_no_action: bool
    subject: str
    text_body: str
    html_body: str


def _fmt_usd(val: Decimal | float | int | None) -> str:
    if val is None:
        return "N/A"
    return f"${float(val):,.2f}"


def _fmt_k(val: Decimal) -> str:
    num = float(val)
    if abs(num) >= 1000:
        return f"${num / 1000.0:.1f}k"
    return f"${num:,.0f}"


def _select_core_symbols(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
) -> tuple[list[str], set[str]]:
    """Return ordered (Top 5 holdings + Core ETFs) symbols and the Core ETF set."""
    core_etfs: list[str] = ["VOO", "QQQM", "SCHD", "VXUS"]
    if constitution.allocation_strategy is not None:
        resolved = constitution.allocation_strategy.resolved_sleeves()
        configured = [k.upper() for k, s in resolved.items() if s.dca_eligible]
        if configured:
            core_etfs = configured

    top5 = [agg.symbol.upper() for agg in snapshot.aggregated_positions[:5]]
    ordered: list[str] = []
    seen: set[str] = set()
    for sym in [*top5, *core_etfs]:
        if sym not in seen:
            seen.add(sym)
            ordered.append(sym)
    return ordered, set(core_etfs)


def _action_badge_style(rec: PDIRecommendation) -> tuple[str, str]:
    """Return (background_hex, text_hex) for a 6-state satellite gate or ETF action pill."""
    if rec.satellite_gate is not None:
        if rec.satellite_gate == SatelliteGateStatus.GREEN_BUY_ZONE:
            return "#DCFCE7", "#166534"
        if rec.satellite_gate == SatelliteGateStatus.GREEN_STARTER:
            return "#ECFDF5", "#047857"
        if rec.satellite_gate == SatelliteGateStatus.YELLOW_ANTI_FOMO:
            return "#FEF3C7", "#92400E"
        if rec.satellite_gate == SatelliteGateStatus.PROFIT_TAKE_TRIM:
            return "#FFEDD5", "#C2410C"
        if rec.satellite_gate in {
            SatelliteGateStatus.CIRCUIT_BREAKER_HOLD,
            SatelliteGateStatus.EXIT_KILL_CRITERIA,
        }:
            return "#FEE2E2", "#991B1B"
        return "#E2E8F0", "#475569"  # GRAY_DATA_MISSING
    if rec.action == PDIAction.STRONG_BUY:
        return "#DCFCE7", "#166534"
    if rec.action == PDIAction.ACCUMULATE:
        return "#DBEAFE", "#1E40AF"
    if rec.action == PDIAction.TRIM:
        return "#FEF3C7", "#92400E"
    if rec.action == PDIAction.EXIT_REVIEW:
        return "#FEE2E2", "#991B1B"
    return "#F1F5F9", "#334155"


def _concise_rec_note(rec: PDIRecommendation) -> str:
    if rec.active_override_id:
        return f"已认知例外静默中 ({rec.active_override_id})"
    if rec.override_status_note and "INVALIDATED" in rec.override_status_note:
        return f"例外失效已唤醒：{rec.override_status_note[:70]}"

    suffix_parts: list[str] = []
    if rec.satellite_gate is not None:
        band = rec.compact_valuation_band
        if band:
            suffix_parts.append(band)
        if rec.sizing_hint:
            suffix_parts.append(rec.sizing_hint)
        if rec.industry_trend_regime:
            suffix_parts.append(f"行业:{rec.industry_trend_regime}")
        if rec.percentile_confidence:
            suffix_parts.append(f"置信:{rec.percentile_confidence}")
        if rec.unfreeze_conditions:
            uf_text = "；".join(rec.unfreeze_conditions[:2])
            if len(rec.unfreeze_conditions) > 2:
                uf_text += f" 等{len(rec.unfreeze_conditions)}项"
            suffix_parts.append(f"解封:{uf_text}")
    suffix = f" [{' | '.join(suffix_parts)}]" if suffix_parts else ""

    if rec.conflict_resolution_note:
        note = rec.conflict_resolution_note
        if len(note) > 85:
            note = note[:82] + "..."
        return f"{note}{suffix}"
    if rec.buy_zone_price is not None:
        return f"30% 分位买入线 ${rec.buy_zone_price}{suffix}"
    if rec.evidence:
        first = rec.evidence[0]
        base = first[:82] + ("..." if len(first) > 85 else "")
        return f"{base}{suffix}"
    return f"常规持有{suffix}"


def _compute_staleness_warning(snapshot: PortfolioSnapshot) -> str | None:
    """Warn gently if broker position basis date is > 2 calendar days behind snapshot.as_of."""
    if not snapshot.broker_basis_dates:
        return None
    ref_day = snapshot.as_of.date()
    stale_parts: list[str] = []
    for broker, raw_dt in sorted(snapshot.broker_basis_dates.items()):
        try:
            basis_day = date.fromisoformat(str(raw_dt)[:10])
        except ValueError:
            continue
        age_days = (ref_day - basis_day).days
        if age_days > 2:
            stale_parts.append(
                f"{broker} 持仓基准日为 {basis_day.isoformat()}（已距今 {age_days} 天）"
            )
    if not stale_parts:
        return None
    return (
        "持仓同步提示："
        + "；".join(stale_parts)
        + "，如近期有买卖可运行 sync-robinhood / sync-snaptrade 更新。"
    )


def _build_discipline_note(
    shield_plan: ShieldDeploymentPlan | None,
    pdi_result: PDIRunResult,
) -> str:
    if shield_plan is not None and shield_plan.is_actionable_deployment:
        if shield_plan.credit_risk_warning:
            return (
                "阶梯抄底 + 信用复核纪律：距历史高点(ATH)回撤已触及 SGOV 释放档位，"
                "但高收益债利差 HY OAS 同步走阔，请先核查宏观信用与企业盈利风险再分批部署，"
                "基础月度定投照常推进。"
            )
        return (
            "阶梯抄底纪律：距历史高点(ATH)回撤已触及 SGOV 目标水位，按计划买入欠配核心 ETF，"
            "切忌临场犹豫或追逐题材股。"
        )
    if shield_plan is not None:
        dd = shield_plan.benchmark.drawdown_ath_pct
        if dd is not None and dd <= Decimal("-10.0"):
            return (
                "高波动纪律提示：基准 ETF 距历史高点(ATH)回撤已超 10%，尚未触及 15% 抄底线；"
                "请保持定力，严格遵守纯欠配定投纪律，不提前打光 SGOV 弹药。"
            )
    if pdi_result.drawdown_review_triggered:
        return "回撤复盘纪律：已触发组合回撤检查阈值，优先核验核心持仓护城河与现金底线。"
    return "常态复利纪律：市场处于常规区间，保持零噪音巡航，让月度纯欠配定投自然工作。"


def _render_progress_bar_html(
    label: str,
    actual_pct: Decimal,
    target_pct: Decimal,
    color: str,
) -> str:
    width = max(0.0, min(100.0, float(actual_pct)))
    return (
        '<tr>'
        f'<td style="padding:5px 0;font-size:12px;color:#334155;width:110px;">{escape(label)}</td>'
        '<td style="padding:5px 8px;">'
        '<div style="background:#E2E8F0;border-radius:999px;height:8px;'
        'width:100%;overflow:hidden;">'
        f'<div style="background:{color};height:8px;width:{width:.1f}%;border-radius:999px;"></div>'
        '</div></td>'
        f'<td style="padding:5px 0;font-size:12px;color:#0F172A;text-align:right;'
        f'white-space:nowrap;width:110px;"><strong>{actual_pct:.1f}%</strong> / '
        f'<span style="color:#64748B;">{target_pct:.0f}%</span></td>'
        '</tr>'
    )


def _render_shield_html(shield_plan: ShieldDeploymentPlan | None) -> str:
    if shield_plan is None:
        return ""
    b = shield_plan.benchmark
    dd = f"{b.drawdown_ath_pct}%" if b.drawdown_ath_pct is not None else "N/A"
    px = _fmt_usd(b.current_price) if b.current_price is not None else "N/A"
    ath = _fmt_usd(b.ath_price) if b.ath_price is not None else "N/A"
    hy_oas = f"{b.hy_oas_pct}%" if b.hy_oas_pct is not None else "N/A"

    dd_color = "#0F172A"
    if b.drawdown_ath_pct is not None:
        if b.drawdown_ath_pct <= Decimal("-15.0"):
            dd_color = "#B91C1C"
        elif b.drawdown_ath_pct <= Decimal("-10.0"):
            dd_color = "#B45309"

    hy_color = "#B45309" if shield_plan.credit_risk_warning else "#0F172A"

    credit_banner_html = ""
    if shield_plan.credit_risk_warning and shield_plan.credit_risk_message:
        credit_banner_html = (
            '<div style="background:#FFFBEB;border:1px solid #F59E0B;border-left:4px solid #D97706;'
            'border-radius:8px;padding:8px 12px;margin:8px 0 10px 0;font-size:12px;'
            f'color:#92400E;line-height:1.5;">{escape(shield_plan.credit_risk_message)}</div>'
        )

    if shield_plan.is_actionable_deployment:
        accent = "#B91C1C" if shield_plan.regime == ShieldRegime.DEPLOY_T3 else "#C2410C"
        bg = "#FEF2F2" if shield_plan.regime == ShieldRegime.DEPLOY_T3 else "#FFF7ED"
        badge_text = f"SHIELD DEPLOY ({shield_plan.regime.value})"
        deploy_rows = "".join(
            f'<li style="margin:3px 0;"><strong>{escape(ln.symbol)}</strong>: '
            f'<strong>{_fmt_usd(ln.allocated_usd)}</strong> '
            f'<span style="color:#64748B;">'
            f'(实际 {ln.actual_pct}% vs 目标 {ln.target_pct}%)</span></li>'
            for ln in shield_plan.deployment_lines
        )
        triggers_html = "".join(
            f'<li style="margin:2px 0;">{escape(c)}</li>' for c in shield_plan.triggered_conditions
        )
        target_cap_txt = (
            f"目标水位 {shield_plan.target_shield_after_deploy_pct}% · "
            if shield_plan.target_shield_after_deploy_pct is not None
            else ""
        )
        extra_block = (
            f'<ul style="margin:8px 0 6px 18px;padding:0;font-size:12px;color:#334155;">'
            f'{triggers_html}</ul>'
            f'<p style="margin:8px 0 4px 0;font-size:13px;color:{accent};">'
            f'<strong>建议 SGOV 阶梯部署（{target_cap_txt}'
            f'{_fmt_usd(shield_plan.recommended_deploy_usd)} | RECOMMEND_ONLY）：</strong></p>'
            f'<ul style="margin:4px 0 0 18px;padding:0;font-size:12px;color:#0F172A;">'
            f'{deploy_rows}</ul>'
        )
    else:
        accent = "#D97706" if shield_plan.credit_risk_warning else "#1D4ED8"
        bg = "#FFFFFF"
        badge_text = shield_plan.regime.value
        extra_block = ""

    target_display = (
        f"{shield_plan.target_shield_after_deploy_pct}%"
        if shield_plan.target_shield_after_deploy_pct is not None
        else f"{shield_plan.shield_target_pct}%"
    )

    return (
        f'<div style="background:{bg};border:1px solid #E2E8F0;border-left:4px solid {accent};'
        'border-radius:10px;padding:14px 16px;margin:12px 0;">'
        '<table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
        '<td style="font-size:14px;font-weight:700;color:#0F172A;">🛡️ SGOV 历史高点回撤阶梯护盾</td>'
        f'<td align="right"><span style="background:{accent};color:#FFFFFF;font-size:11px;'
        f'font-weight:600;padding:3px 8px;border-radius:999px;">{escape(badge_text)}</span></td>'
        '</tr></table>'
        f'<p style="margin:8px 0 10px 0;font-size:12px;color:#475569;line-height:1.5;">'
        f'{escape(shield_plan.headline)}</p>'
        f'{credit_banner_html}'
        '<table width="100%" cellpadding="6" cellspacing="0" border="0" '
        'style="background:#F8FAFC;border-radius:8px;text-align:center;"><tr>'
        f'<td style="font-size:11px;color:#64748B;">{escape(b.benchmark_symbol)} 现价<br>'
        f'<strong style="font-size:13px;color:#0F172A;">{escape(px)}</strong></td>'
        f'<td style="font-size:11px;color:#64748B;">历史高点 (ATH)<br>'
        f'<strong style="font-size:13px;color:#0F172A;">{escape(ath)}</strong></td>'
        f'<td style="font-size:11px;color:#64748B;">距 ATH 回撤<br>'
        f'<strong style="font-size:13px;color:{dd_color};">{escape(dd)}</strong></td>'
        f'<td style="font-size:11px;color:#64748B;">信用利差 HY OAS<br>'
        f'<strong style="font-size:13px;color:{hy_color};">{escape(hy_oas)}</strong></td>'
        f'<td style="font-size:11px;color:#64748B;">SGOV 现状 / 目标<br>'
        f'<strong style="font-size:13px;color:#0F172A;">{shield_plan.shield_actual_pct}% / '
        f'{target_display}</strong></td>'
        '</tr></table>'
        '<p style="margin:8px 0 0 0;font-size:11px;color:#64748B;line-height:1.5;'
        'background:#F8FAFC;padding:6px 10px;border-radius:6px;">'
        '💡 <strong>大白话规则：</strong>平时留 5% SGOV 当抄底备用金，只盯 '
        f'{escape(b.benchmark_symbol)} 距<strong>历史最高点（ATH）</strong>跌了多少——'
        '跌不到 15% 按兵不动；跌到 <strong>-15% / -20% / -25%</strong> 时分别把 SGOV 目标水位降到 '
        '<strong>3.5% / 2.0% / 0.5%</strong>（打完即止、震荡不重复开火，强留 ≥ '
        f'{shield_plan.operational_floor_pct}% 现金底线），且只补欠配核心 ETF。'
        '若高收益债利差 <strong>HY OAS ≥ 6.5%</strong>，'
        '亮黄灯提醒人工复核信用风险，基础月度定投照常。'
        '</p>'
        f'{extra_block}'
        '</div>'
    )


def _render_index_valuations_html(
    valuations: list[IndexValuationSnapshot] | None,
) -> str:
    """Render compact standalone Core ETF valuation thermometer card (100% display-only)."""
    if not valuations:
        return ""

    cells: list[str] = []
    dates: list[str] = []
    for item in valuations:
        if item.as_of_date:
            dates.append(item.as_of_date)
        zone = item.temperature_zone
        if zone == "偏低":
            pill_bg, pill_fg, bar_color = "#DCFCE7", "#166534", "#16A34A"
        elif zone == "适中":
            pill_bg, pill_fg, bar_color = "#FEF3C7", "#92400E", "#D97706"
        elif zone == "偏高":
            pill_bg, pill_fg, bar_color = "#FEE2E2", "#991B1B", "#DC2626"
        else:
            pill_bg, pill_fg, bar_color = "#E2E8F0", "#475569", "#94A3B8"

        eff_pct = item.effective_percentile_pct
        if eff_pct is not None:
            pct_str = f"{eff_pct:.1f}%"
            bar_width = min(max(float(eff_pct), 0.0), 100.0)
            bar_html = (
                '<div style="background:#E2E8F0;border-radius:999px;height:6px;'
                'width:100%;overflow:hidden;margin:6px 0 4px 0;">'
                f'<div style="background:{bar_color};height:6px;width:{bar_width:.1f}%;'
                'border-radius:999px;"></div></div>'
            )
        else:
            pct_str = "N/A"
            bar_html = ""

        if item.valuation_method == "dividend_yield_percentile":
            yld_str = (
                f"{item.dividend_yield_ttm_pct:.2f}%"
                if item.dividend_yield_ttm_pct is not None
                else "N/A"
            )
            metric_html = (
                f'TTM 股息率 <strong style="font-size:14px;color:#0F172A;">'
                f'{escape(yld_str)}</strong>'
                f' &nbsp;·&nbsp; 估值分位 <strong style="color:{pill_fg};">'
                f'{escape(pct_str)}</strong>'
            )
        else:
            pe_str = f"{item.pe_ttm:.2f}" if item.pe_ttm is not None else "N/A"
            metric_html = (
                f'TTM P/E <strong style="font-size:14px;color:#0F172A;">{escape(pe_str)}</strong>'
                f' &nbsp;·&nbsp; 历史分位 <strong style="color:{pill_fg};">'
                f'{escape(pct_str)}</strong>'
            )

        sub_parts: list[str] = []
        if item.compact_price_band:
            sub_parts.append(item.compact_price_band)
        if item.pb is not None:
            pb_txt = f"PB {item.pb:.2f}"
            if item.pb_percentile_pct is not None:
                pb_txt += f" ({item.pb_percentile_pct:.1f}%分位)"
            sub_parts.append(pb_txt)
        if item.fetch_error:
            sub_parts.append(item.fetch_error)
        default_src = (
            "股息率分位"
            if item.valuation_method == "dividend_yield_percentile"
            else "蛋卷指数估值"
        )
        sub_line = " · ".join(sub_parts) if sub_parts else default_src

        cells.append(
            '<td width="50%" valign="top" style="background:#F8FAFC;border:1px solid #E2E8F0;'
            'border-radius:8px;padding:10px 12px;">'
            '<table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
            f'<td style="font-size:12px;font-weight:700;color:#0F172A;">'
            f'{escape(item.name)} <span style="color:#2563EB;font-size:11px;">'
            f'({escape(item.etf_symbol)})</span></td>'
            f'<td align="right"><span style="background:{pill_bg};color:{pill_fg};'
            'font-size:10px;font-weight:600;padding:2px 6px;border-radius:999px;">'
            f'{escape(zone)}</span></td>'
            '</tr></table>'
            f'<div style="margin-top:6px;font-size:12px;color:#334155;">{metric_html}</div>'
            f'{bar_html}'
            f'<div style="font-size:10px;color:#64748B;">{escape(sub_line)}</div>'
            '</td>'
        )

    rows_html_parts: list[str] = []
    for idx in range(0, len(cells), 2):
        pair = cells[idx : idx + 2]
        if len(pair) == 1:
            pair.append('<td width="50%"></td>')
        rows_html_parts.append(f'<tr>{"".join(pair)}</tr>')

    date_badge = f"更新 {escape(max(dates))}" if dates else "公开估值"
    return (
        '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-left:4px solid #6366F1;'
        'border-radius:10px;padding:14px 16px;margin:12px 0;">'
        '<table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
        '<td style="font-size:14px;font-weight:700;color:#0F172A;">'
        '🌡️ 宽基指数估值温度计（Display-Only）</td>'
        f'<td align="right" style="font-size:11px;color:#64748B;">{date_badge}</td>'
        '</tr></table>'
        '<table width="100%" cellpadding="0" cellspacing="6" border="0" style="margin-top:6px;">'
        f'{"".join(rows_html_parts)}</table>'
        '<p style="margin:6px 0 0 0;font-size:11px;color:#64748B;line-height:1.5;'
        'background:#F8FAFC;padding:6px 10px;border-radius:6px;">'
        '💡 <strong>大白话说明：</strong>分位越低代表相对历史越便宜（&lt;30% 偏低 / '
        '30%–70% 适中 / &gt;70% 偏高；SCHD/VXUS 为股息率反向分位）。'
        '<strong>仅作市场冷热参考</strong>，'
        '绝不因高估卖出核心 ETF，也不改变纯欠配定投与 SGOV 护盾纪律。'
        '</p>'
        '</div>'
    )


def _render_watchlist_html(
    pdi_result: PDIRunResult,
    *,
    observation_mode: bool = False,
) -> str:
    """Render compact watchlist vigil card for unheld satellite dossiers (PRD v1.8)."""
    wl_recs = [r for r in pdi_result.recommendations if r.is_watchlist]
    if not wl_recs:
        return ""

    rows_html: list[str] = []
    for rec in wl_recs:
        px_str = _fmt_usd(rec.current_price) if rec.current_price > Decimal("0") else "N/A"
        if observation_mode:
            badge = (
                '<span style="background:#F1F5F9;color:#475569;font-size:11px;'
                'padding:2px 7px;border-radius:999px;">观察暂停</span>'
            )
        else:
            bg, fg = _action_badge_style(rec)
            badge = (
                f'<span style="background:{bg};color:{fg};font-size:11px;font-weight:600;'
                f'padding:2px 7px;border-radius:999px;white-space:nowrap;">'
                f'{escape(rec.display_signal)}</span>'
            )
        band_str = rec.compact_valuation_band or "—"
        ind_str = rec.industry_trend_regime or "—"
        hint_str = rec.sizing_hint or rec.conflict_resolution_note or "持续跟踪"
        if len(hint_str) > 60:
            hint_str = hint_str[:57] + "..."
        rows_html.append(
            '<tr style="border-bottom:1px solid #F1F5F9;">'
            f'<td style="padding:7px 4px;font-size:12px;font-weight:700;color:#0F172A;">'
            f'{escape(rec.symbol)}</td>'
            f'<td style="padding:7px 4px;font-size:12px;color:#334155;text-align:right;">'
            f'{escape(px_str)}</td>'
            f'<td style="padding:7px 4px;text-align:center;">{badge}</td>'
            f'<td style="padding:7px 4px;font-size:10px;color:#475569;">{escape(band_str)}</td>'
            f'<td style="padding:7px 4px;font-size:10px;color:#6366F1;">{escape(ind_str)}</td>'
            f'<td style="padding:7px 4px;font-size:10px;color:#475569;">{escape(hint_str)}</td>'
            '</tr>'
        )

    return (
        '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-left:4px solid #0EA5E9;'
        'border-radius:10px;padding:14px 16px;margin:12px 0;">'
        '<div style="font-size:14px;font-weight:700;color:#0F172A;margin-bottom:8px;">'
        '🔭 观察池守夜（Watchlist — 已建档未持仓）</div>'
        '<table width="100%" cellpadding="0" cellspacing="0" border="0">'
        '<thead><tr style="border-bottom:1px solid #E2E8F0;color:#64748B;font-size:11px;">'
        '<th align="left" style="padding:5px 4px;">代码</th>'
        '<th align="right" style="padding:5px 4px;">现价</th>'
        '<th align="center" style="padding:5px 4px;">门禁</th>'
        '<th align="left" style="padding:5px 4px;">四档价格带</th>'
        '<th align="left" style="padding:5px 4px;">行业(参考)</th>'
        '<th align="left" style="padding:5px 4px;">建议</th>'
        '</tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody></table>'
        '</div>'
    )


def _calc_pnl(
    *,
    market_value: Decimal,
    quantity: Decimal | None,
    average_cost: Decimal | None,
    explicit_pnl: Decimal | None = None,
) -> tuple[Decimal | None, Decimal | None]:
    """Compute (unrealized_pnl_usd, unrealized_pnl_pct) from position cost basis."""
    cost_basis: Decimal | None = None
    if quantity is not None and average_cost is not None and quantity > 0 and average_cost > 0:
        cost_basis = (quantity * average_cost).quantize(Decimal("0.01"))
    pnl_usd: Decimal | None = None
    if explicit_pnl is not None:
        pnl_usd = explicit_pnl.quantize(Decimal("0.01"))
    elif cost_basis is not None:
        pnl_usd = (market_value - cost_basis).quantize(Decimal("0.01"))

    if pnl_usd is None:
        return None, None
    pnl_pct: Decimal | None = None
    if cost_basis is not None and cost_basis > 0:
        pnl_pct = ((pnl_usd / cost_basis) * Decimal("100")).quantize(Decimal("0.1"))
    return pnl_usd, pnl_pct


def _fmt_pnl_cell_html(pnl_usd: Decimal | None, pnl_pct: Decimal | None) -> str:
    if pnl_usd is None:
        return '<span style="color:#94A3B8;font-size:11px;">—</span>'
    color = "#15803D" if pnl_usd >= 0 else "#B91C1C"
    sign = "+" if pnl_usd >= 0 else "-"
    usd_str = f"{sign}${abs(pnl_usd):,.2f}"
    if pnl_pct is not None:
        pct_sign = "+" if pnl_pct >= 0 else ""
        return (
            f'<span style="color:{color};font-size:11px;font-weight:600;white-space:nowrap;">'
            f'{escape(usd_str)}</span><br>'
            f'<span style="color:{color};font-size:10px;white-space:nowrap;">'
            f'{pct_sign}{pnl_pct:.1f}%</span>'
        )
    return (
        f'<span style="color:{color};font-size:11px;font-weight:600;white-space:nowrap;">'
        f'{escape(usd_str)}</span>'
    )


def _render_core_holdings_html(
    snapshot: PortfolioSnapshot,
    pdi_result: PDIRunResult,
    rebalance: RebalanceReport | None,
    core_symbols: list[str],
    core_etfs: set[str],
    *,
    observation_mode: bool = False,
) -> str:
    pos_by_sym = {agg.symbol.upper(): agg for agg in snapshot.aggregated_positions}
    rec_by_sym = {rec.symbol.upper(): rec for rec in pdi_result.recommendations}

    rows_html: list[str] = []
    shown_symbols: set[str] = set()
    for sym in core_symbols:
        pos = pos_by_sym.get(sym)
        rec = rec_by_sym.get(sym)
        if pos is None and rec is None:
            continue
        shown_symbols.add(sym)
        price_str = (
            _fmt_usd(rec.current_price)
            if rec is not None
            else (_fmt_usd(pos.market_price) if pos is not None else "N/A")
        )
        weight_str = f"{pos.weight_pct:.2f}%" if pos is not None else "0.00%"
        if pos is not None:
            pnl_usd, pnl_pct = _calc_pnl(
                market_value=pos.total_market_value,
                quantity=pos.total_quantity,
                average_cost=pos.weighted_average_cost,
            )
            pnl_html = _fmt_pnl_cell_html(pnl_usd, pnl_pct)
        else:
            pnl_html = '<span style="color:#94A3B8;font-size:11px;">—</span>'
        tag = ' <span style="color:#2563EB;font-size:10px;">CORE</span>' if sym in core_etfs else ""
        if observation_mode:
            badge = (
                '<span style="background:#F1F5F9;color:#475569;font-size:11px;'
                'padding:2px 7px;border-radius:999px;">观察暂停</span>'
            )
            note = "持仓快照超30天未校准，暂停买卖建议"
        elif rec is not None:
            bg, fg = _action_badge_style(rec)
            badge = (
                f'<span style="background:{bg};color:{fg};font-size:11px;font-weight:600;'
                f'padding:2px 7px;border-radius:999px;white-space:nowrap;">'
                f'{escape(rec.display_signal)}</span>'
            )
            note = _concise_rec_note(rec)
        else:
            badge = (
                '<span style="background:#F1F5F9;color:#475569;font-size:11px;'
                'padding:2px 7px;border-radius:999px;">待建仓</span>'
            )
            note = "目标 Core ETF，优先通过月度 DCA 补足"

        rows_html.append(
            '<tr style="border-bottom:1px solid #F1F5F9;">'
            f'<td style="padding:7px 4px;font-size:12px;font-weight:700;color:#0F172A;">'
            f'{escape(sym)}{tag}</td>'
            f'<td style="padding:7px 4px;font-size:12px;color:#334155;text-align:right;">'
            f'{escape(price_str)}</td>'
            f'<td style="padding:7px 4px;font-size:12px;color:#0F172A;text-align:right;'
            f'font-weight:600;">{escape(weight_str)}</td>'
            f'<td style="padding:7px 4px;text-align:right;line-height:1.25;">{pnl_html}</td>'
            f'<td style="padding:7px 4px;text-align:center;">{badge}</td>'
            f'<td style="padding:7px 4px;font-size:11px;color:#475569;">{escape(note)}</td>'
            '</tr>'
        )

    other_positions = [
        agg for agg in snapshot.aggregated_positions if agg.symbol.upper() not in shown_symbols
    ]
    other_count = len(other_positions)
    other_weight = sum((agg.weight_pct for agg in other_positions), Decimal("0.00"))
    summary_parts: list[str] = []
    if other_count > 0:
        summary_parts.append(
            f"其余 {other_count} 只中小持仓合计占 <strong>{other_weight:.2f}%</strong>"
        )
    if rebalance is not None and rebalance.prohibited_holdings:
        proh_cnt = len(rebalance.prohibited_holdings)
        proh_pct = f"{rebalance.prohibited_total_pct:.2f}%"
        summary_parts.append(
            f"其中 <strong>{proh_cnt} 只待清理禁止资产占 {proh_pct}</strong>"
            "（建议结合税务逐步切换至 Core ETF）"
        )
    footer_html = (
        f'<p style="margin:10px 0 0 0;padding:8px 10px;background:#F8FAFC;border-radius:6px;'
        f'font-size:12px;color:#475569;">{"；".join(summary_parts)}。</p>'
        if summary_parts
        else ""
    )

    return (
        '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:10px;'
        'padding:14px 16px;margin:12px 0;">'
        '<div style="font-size:14px;font-weight:700;color:#0F172A;margin-bottom:8px;">'
        '🎯 核心大仓位简表（可交易账户汇总：Top 5 + 4 Core ETF）</div>'
        '<table width="100%" cellpadding="0" cellspacing="0" border="0">'
        '<thead><tr style="border-bottom:1px solid #E2E8F0;color:#64748B;font-size:11px;">'
        '<th align="left" style="padding:5px 4px;">代码</th>'
        '<th align="right" style="padding:5px 4px;">现价</th>'
        '<th align="right" style="padding:5px 4px;">权重</th>'
        '<th align="right" style="padding:5px 4px;">盈亏</th>'
        '<th align="center" style="padding:5px 4px;">信号 / 门禁</th>'
        '<th align="left" style="padding:5px 4px;">状态 / 备注</th>'
        '</tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody></table>'
        f'{footer_html}'
        '</div>'
    )


def _account_tax_badge(account_type: AccountType) -> tuple[str, str, str]:
    """Return (label, bg_hex, fg_hex) for an account tax type."""
    if account_type == AccountType.ROTH_IRA:
        return "Roth IRA", "#DCFCE7", "#166534"
    if account_type == AccountType.TRADITIONAL_IRA:
        return "Traditional IRA", "#DBEAFE", "#1E40AF"
    if account_type == AccountType.ROLLOVER_IRA:
        return "Rollover IRA", "#DBEAFE", "#1E40AF"
    if account_type == AccountType.TAXABLE:
        return "应税账户", "#F1F5F9", "#334155"
    return account_type.value, "#F1F5F9", "#475569"


def _compute_account_summaries(snapshot: PortfolioSnapshot) -> list[dict[str, object]]:
    """Aggregate per-account NLV, invested value, cash, weight, and sorted holdings."""
    acct_meta = {acct.account_id: acct for acct in snapshot.accounts}
    pos_by_acct: dict[str, list[Position]] = {}
    for pos in snapshot.positions:
        pos_by_acct.setdefault(pos.account_id, []).append(pos)

    cash_by_acct: dict[str, list[CashBalance]] = {}
    for cash in snapshot.cash_balances:
        cash_by_acct.setdefault(cash.account_id, []).append(cash)

    ordered_ids: list[str] = [acct.account_id for acct in snapshot.accounts]
    for aid in [*pos_by_acct.keys(), *cash_by_acct.keys()]:
        if aid not in ordered_ids:
            ordered_ids.append(aid)

    total_nlv = snapshot.net_liquidation_value
    summaries: list[dict[str, object]] = []
    for aid in ordered_ids:
        acct = acct_meta.get(aid)
        acct_positions = sorted(
            pos_by_acct.get(aid, []),
            key=lambda p: p.market_value,
            reverse=True,
        )
        acct_cash_rows = cash_by_acct.get(aid, [])
        invested = sum((p.market_value for p in acct_positions), Decimal("0"))
        cash_val = sum((c.amount for c in acct_cash_rows), Decimal("0"))
        acct_nlv = invested + cash_val
        pct_of_total = (
            ((acct_nlv / total_nlv) * Decimal("100")).quantize(Decimal("0.01"))
            if total_nlv > Decimal("0")
            else Decimal("0.00")
        )
        acct_type = (
            acct.account_type
            if acct is not None
            else (acct_positions[0].account_type if acct_positions else AccountType.UNKNOWN)
        )
        broker_val = (
            acct.broker.value
            if acct is not None
            else (acct_positions[0].broker.value if acct_positions else "other")
        )
        if acct is not None and acct.account_name:
            name = acct.account_name
            if broker_val == "fidelity" and "fidelity" not in name.lower():
                name = f"Fidelity · {name}"
        elif acct_type == AccountType.ROTH_IRA:
            name = f"Roth IRA ({aid})"
        else:
            name = aid

        summaries.append(
            {
                "account_id": aid,
                "broker": broker_val,
                "account_name": name,
                "account_type": acct_type,
                "invested_value": invested,
                "cash_value": cash_val,
                "nlv": acct_nlv,
                "pct_of_total": pct_of_total,
                "positions": acct_positions,
            }
        )

    summaries.sort(key=lambda item: Decimal(str(item["nlv"])), reverse=True)
    return summaries


def _render_accounts_breakdown_html(
    snapshot: PortfolioSnapshot,
    *,
    non_decision_brokers: set[str] | None = None,
) -> str:
    summaries = _compute_account_summaries(snapshot)
    if not summaries:
        return ""
    excluded_brokers = non_decision_brokers if non_decision_brokers is not None else {"schwab"}

    # Broker-level rollup strip when >= 2 brokers are present (e.g. Robinhood + Fidelity + Schwab)
    broker_totals: dict[str, dict[str, object]] = {}
    for item in summaries:
        b = str(item.get("broker") or "other")
        entry = broker_totals.setdefault(
            b,
            {"nlv": Decimal("0"), "invested": Decimal("0"), "cash": Decimal("0"), "count": 0},
        )
        entry["nlv"] = Decimal(str(entry["nlv"])) + Decimal(str(item["nlv"]))
        entry["invested"] = Decimal(str(entry["invested"])) + Decimal(str(item["invested_value"]))
        entry["cash"] = Decimal(str(entry["cash"])) + Decimal(str(item["cash_value"]))
        entry["count"] = int(entry["count"]) + 1  # type: ignore[arg-type]

    broker_strip_html = ""
    if len(broker_totals) >= 2:
        total_nlv = snapshot.net_liquidation_value
        broker_cells: list[str] = []
        for b_key, b_data in sorted(
            broker_totals.items(),
            key=lambda kv: Decimal(str(kv[1]["nlv"])),
            reverse=True,
        ):
            b_nlv = Decimal(str(b_data["nlv"]))
            b_inv = Decimal(str(b_data["invested"]))
            b_cash = Decimal(str(b_data["cash"]))
            b_cnt = int(b_data["count"])  # type: ignore[arg-type]
            b_pct = (
                ((b_nlv / total_nlv) * Decimal("100")).quantize(Decimal("0.1"))
                if total_nlv > Decimal("0")
                else Decimal("0.0")
            )
            b_label = b_key.capitalize()
            broker_cells.append(
                '<td style="background:#F1F5F9;border:1px solid #E2E8F0;border-radius:8px;'
                'padding:8px 10px;vertical-align:top;">'
                f'<div style="font-size:11px;color:#475569;font-weight:700;">'
                f'{escape(b_label)}（{b_cnt} 账户 · {b_pct}%）</div>'
                f'<div style="font-size:15px;font-weight:800;color:#0F172A;margin-top:2px;">'
                f'{escape(_fmt_usd(b_nlv))}</div>'
                f'<div style="font-size:10px;color:#64748B;margin-top:2px;">'
                f'持仓 {escape(_fmt_usd(b_inv))} · 现金 {escape(_fmt_usd(b_cash))}</div>'
                '</td>'
            )
        broker_strip_html = (
            '<table width="100%" cellpadding="0" cellspacing="6" border="0" '
            'style="margin:8px -6px 4px -6px;"><tr>'
            f'{"".join(broker_cells)}'
            '</tr></table>'
        )

    top_n = 5 if len(summaries) >= 4 else 8
    blocks: list[str] = []
    for item in summaries:
        acct_type = item["account_type"]
        assert isinstance(acct_type, AccountType)
        acct_name = str(item["account_name"])
        broker_key = str(item.get("broker") or "").lower()
        is_401k = "401(k)" in acct_name.lower() or "401k" in acct_name.lower()
        is_excluded_broker = broker_key in excluded_brokers
        is_overview_only = is_401k or is_excluded_broker
        if is_401k:
            badge_label, badge_bg, badge_fg = ("401(k) · 仅概览", "#FEF3C7", "#92400E")
            overview_note = "雇主 401(k) 计划仅保留于资产总览，不参与个股/ETF 仓位计算与交易决策。"
        elif is_excluded_broker:
            b_disp = broker_key.capitalize() or "非决策"
            badge_label, badge_bg, badge_fg = (f"{b_disp} · 仅概览", "#FEF3C7", "#92400E")
            overview_note = f"{b_disp} 账户仅保留于资产总览，不参与个股/ETF 仓位计算与交易决策。"
        else:
            badge_label, badge_bg, badge_fg = _account_tax_badge(acct_type)
            overview_note = ""
        acct_nlv = Decimal(str(item["nlv"]))
        invested = Decimal(str(item["invested_value"]))
        cash_val = Decimal(str(item["cash_value"]))
        pct_total = Decimal(str(item["pct_of_total"]))
        acct_positions: list[Position] = item["positions"]  # type: ignore[assignment]

        if is_overview_only:
            holdings_html = (
                '<div style="margin-top:5px;font-size:11px;color:#64748B;">'
                f'{escape(overview_note)}</div>'
            )
            blocks.append(
                '<div style="background:#FFFBEB;border:1px solid #FDE68A;border-radius:8px;'
                'padding:10px 12px;margin-top:8px;">'
                '<table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
                f'<td style="font-size:13px;font-weight:700;color:#0F172A;">'
                f'{escape(acct_name)} '
                f'<span style="background:{badge_bg};color:{badge_fg};font-size:10px;'
                f'font-weight:600;padding:2px 6px;border-radius:999px;">'
                f'{escape(badge_label)}</span></td>'
                f'<td align="right" style="font-size:13px;font-weight:700;color:#0F172A;">'
                f'{_fmt_usd(acct_nlv)} '
                f'<span style="font-size:11px;font-weight:500;color:#64748B;">'
                f'({pct_total:.1f}%)</span></td>'
                '</tr></table>'
                f'{holdings_html}'
                '</div>'
            )
            continue

        top_positions = acct_positions[:top_n]
        rest_positions = acct_positions[top_n:]
        pos_rows: list[str] = []
        for pos in top_positions:
            acct_wt = (
                ((pos.market_value / acct_nlv) * Decimal("100")).quantize(Decimal("0.01"))
                if acct_nlv > Decimal("0")
                else Decimal("0.00")
            )
            qty_str = (
                f"{pos.quantity.normalize():f}"
                if pos.quantity is not None
                else "N/A"
            )
            if "." in qty_str and len(qty_str.split(".", 1)[1]) > 4:
                qty_str = f"{pos.quantity:.4f}".rstrip("0").rstrip(".")  # type: ignore[str-format]
            pnl_usd, pnl_pct = _calc_pnl(
                market_value=pos.market_value,
                quantity=pos.quantity,
                average_cost=pos.average_cost,
                explicit_pnl=pos.unrealized_pnl,
            )
            pnl_html = _fmt_pnl_cell_html(pnl_usd, pnl_pct)
            pos_rows.append(
                '<tr style="border-bottom:1px solid #F1F5F9;">'
                f'<td style="padding:5px 4px;font-size:12px;font-weight:700;color:#0F172A;">'
                f'{escape(pos.symbol)}</td>'
                f'<td style="padding:5px 4px;font-size:11px;color:#475569;text-align:right;">'
                f'{escape(qty_str)}</td>'
                f'<td style="padding:5px 4px;font-size:11px;color:#475569;text-align:right;">'
                f'{escape(_fmt_usd(pos.market_price))}</td>'
                f'<td style="padding:5px 4px;font-size:12px;color:#0F172A;text-align:right;'
                f'font-weight:600;">{escape(_fmt_usd(pos.market_value))}</td>'
                f'<td style="padding:5px 4px;text-align:right;line-height:1.2;">{pnl_html}</td>'
                f'<td style="padding:5px 4px;font-size:11px;color:#64748B;text-align:right;">'
                f'{acct_wt:.1f}%</td>'
                '</tr>'
            )

        if pos_rows:
            rest_note = ""
            if rest_positions:
                rest_mv = sum((p.market_value for p in rest_positions), Decimal("0"))
                rest_pct = (
                    ((rest_mv / acct_nlv) * Decimal("100")).quantize(Decimal("0.1"))
                    if acct_nlv > Decimal("0")
                    else Decimal("0.0")
                )
                rest_note = (
                    f'<div style="margin-top:5px;font-size:11px;color:#64748B;">'
                    f'其余 {len(rest_positions)} 只持仓合计 {_fmt_usd(rest_mv)}'
                    f'（占该账户 {rest_pct}%）</div>'
                )
            holdings_html = (
                '<table width="100%" cellpadding="0" cellspacing="0" border="0" '
                'style="margin-top:6px;">'
                '<thead><tr style="border-bottom:1px solid #E2E8F0;color:#64748B;font-size:10px;">'
                '<th align="left" style="padding:3px 4px;">代码</th>'
                '<th align="right" style="padding:3px 4px;">数量</th>'
                '<th align="right" style="padding:3px 4px;">现价</th>'
                '<th align="right" style="padding:3px 4px;">市值</th>'
                '<th align="right" style="padding:3px 4px;">盈亏</th>'
                '<th align="right" style="padding:3px 4px;">账户占比</th>'
                '</tr></thead>'
                f'<tbody>{"".join(pos_rows)}</tbody></table>{rest_note}'
            )
        else:
            holdings_html = (
                '<div style="margin-top:6px;font-size:12px;color:#64748B;">'
                '暂无股票/ETF持仓（全部为现金）。</div>'
            )

        blocks.append(
            '<div style="background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;'
            'padding:10px 12px;margin-top:8px;">'
            '<table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
            f'<td style="font-size:13px;font-weight:700;color:#0F172A;">'
            f'{escape(acct_name)} '
            f'<span style="background:{badge_bg};color:{badge_fg};font-size:10px;'
            f'font-weight:600;padding:2px 6px;border-radius:999px;">{escape(badge_label)}</span>'
            '</td>'
            f'<td align="right" style="font-size:13px;font-weight:700;color:#0F172A;">'
            f'{_fmt_usd(acct_nlv)} '
            f'<span style="font-size:11px;font-weight:500;color:#64748B;">'
            f'({pct_total:.1f}%)</span></td>'
            '</tr></table>'
            f'<div style="font-size:11px;color:#475569;margin-top:3px;">'
            f'持仓 {_fmt_usd(invested)} · 现金 {_fmt_usd(cash_val)} · '
            f'共 {len(acct_positions)} 只标的</div>'
            f'{holdings_html}'
            '</div>'
        )

    return (
        '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:10px;'
        'padding:14px 16px;margin:12px 0;">'
        '<div style="font-size:14px;font-weight:700;color:#0F172A;margin-bottom:4px;">'
        '🏦 分账户概览与持仓明细</div>'
        '<div style="font-size:11px;color:#64748B;">'
        '上方为跨券商总汇总；以下按券商小计及各独立账户（Taxable / Roth IRA / 仅概览）展示。</div>'
        f'{broker_strip_html}'
        f'{"".join(blocks)}'
        '</div>'
    )


def _build_accounts_breakdown_text(
    snapshot: PortfolioSnapshot,
    *,
    non_decision_brokers: set[str] | None = None,
) -> list[str]:
    summaries = _compute_account_summaries(snapshot)
    if not summaries:
        return []
    excluded_brokers = non_decision_brokers if non_decision_brokers is not None else {"schwab"}
    lines = ["", "分账户概览与持仓明细："]
    for item in summaries:
        acct_type = item["account_type"]
        assert isinstance(acct_type, AccountType)
        acct_name = str(item["account_name"])
        broker_key = str(item.get("broker") or "").lower()
        is_401k = "401(k)" in acct_name.lower() or "401k" in acct_name.lower()
        is_excluded_broker = broker_key in excluded_brokers
        acct_nlv = Decimal(str(item["nlv"]))
        invested = Decimal(str(item["invested_value"]))
        cash_val = Decimal(str(item["cash_value"]))
        pct_total = Decimal(str(item["pct_of_total"]))
        if is_401k:
            lines.append(
                f"* {acct_name} [401(k) · 仅概览]: 净值 {_fmt_usd(acct_nlv)} ({pct_total:.1f}%)"
            )
            lines.append("  说明: 雇主 401(k) 计划仅保留于资产总览，不纳入决策。")
            continue
        if is_excluded_broker:
            b_disp = broker_key.capitalize() or "非决策"
            lines.append(
                f"* {acct_name} [{b_disp} · 仅概览]: 净值 {_fmt_usd(acct_nlv)} ({pct_total:.1f}%)"
            )
            lines.append(f"  说明: {b_disp} 账户仅保留于资产总览，不纳入决策。")
            continue
        badge_label, _, _ = _account_tax_badge(acct_type)
        acct_positions: list[Position] = item["positions"]  # type: ignore[assignment]
        lines.append(
            f"* {acct_name} [{badge_label}]: 净值 {_fmt_usd(acct_nlv)} ({pct_total:.1f}%) | "
            f"持仓 {_fmt_usd(invested)} | 现金 {_fmt_usd(cash_val)}"
        )
        if acct_positions:
            top_str = ", ".join(
                f"{p.symbol} {_fmt_usd(p.market_value)}" for p in acct_positions[:6]
            )
            extra = f" 等共 {len(acct_positions)} 只" if len(acct_positions) > 6 else ""
            lines.append(f"  持仓: {top_str}{extra}")
        else:
            lines.append("  持仓: 无（全现金）")
    return lines


def _render_dca_and_progress_html(
    dca_plan: DCARoutingPlan | None,
    rebalance: RebalanceReport | None,
) -> str:
    if dca_plan is None and rebalance is None:
        return ""

    dca_section = ""
    if dca_plan is not None:
        pills = "".join(
            '<td style="background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;'
            'padding:8px 10px;text-align:center;">'
            f'<div style="font-size:12px;font-weight:700;color:#0F172A;">{escape(ln.symbol)}</div>'
            f'<div style="font-size:14px;font-weight:700;color:#2563EB;margin:2px 0;">'
            f'{_fmt_usd(ln.allocated_usd)}</div>'
            f'<div style="font-size:10px;color:#64748B;">缺口 {ln.deficit_pct}% · '
            f'实 {ln.actual_pct}% / 目 {ln.target_pct}%</div>'
            '</td>'
            for ln in dca_plan.lines
        )
        dca_section = (
            f'<div style="font-size:12px;color:#475569;margin-bottom:6px;">'
            f'本月定投预算 <strong>{_fmt_usd(dca_plan.total_amount_usd)}</strong>'
            f'（预设：<code>{escape(dca_plan.active_preset)}</code>）</div>'
            '<p style="margin:0 0 8px 0;font-size:11px;color:#64748B;line-height:1.5;'
            'background:#F8FAFC;padding:6px 10px;border-radius:6px;">'
            '💡 <strong>大白话规则：</strong>每月定投<strong>“谁落后目标比例最多就买谁，'
            '绝不为了凑比例卖股票”</strong>（省税省手续费）。平时小波动不管，只有偏离目标 '
            '<strong>≥ 5 个百分点</strong>或相对偏离 <strong>≥ 25%</strong> 才提醒手动再平衡。'
            '</p>'
            '<table width="100%" cellpadding="0" cellspacing="6" border="0">'
            f'<tr>{pills}</tr></table>'
        )

    progress_section = ""
    if rebalance is not None and rebalance.sleeves:
        core_actual = sum(
            (s.actual_pct for s in rebalance.sleeves if s.role == "core_etf"), Decimal("0")
        )
        core_target = sum(
            (s.target_pct for s in rebalance.sleeves if s.role == "core_etf"), Decimal("0")
        )
        shield_actual = sum(
            (s.actual_pct for s in rebalance.sleeves if s.role == "shield"), Decimal("0")
        )
        shield_target = sum(
            (s.target_pct for s in rebalance.sleeves if s.role == "shield"), Decimal("0")
        )
        sat_actual = sum(
            (s.actual_pct for s in rebalance.sleeves if s.role == "satellite"), Decimal("0")
        )
        sat_target = sum(
            (s.target_pct for s in rebalance.sleeves if s.role == "satellite"), Decimal("0")
        )
        bars = "".join(
            [
                _render_progress_bar_html("Core ETF 核心", core_actual, core_target, "#2563EB"),
                _render_progress_bar_html(
                    "SGOV / 现金护盾", shield_actual, shield_target, "#10B981"
                ),
                _render_progress_bar_html("卫星个股", sat_actual, sat_target, "#F59E0B"),
                _render_progress_bar_html(
                    "禁止资产 (目标 0%)",
                    rebalance.prohibited_total_pct,
                    Decimal("0"),
                    "#EF4444",
                ),
            ]
        )
        progress_section = (
            '<div style="margin-top:12px;padding-top:10px;border-top:1px solid #F1F5F9;">'
            '<div style="font-size:12px;font-weight:600;color:#334155;margin-bottom:4px;">'
            '资产结构目标进度</div>'
            f'<table width="100%" cellpadding="0" cellspacing="0" border="0">{bars}</table>'
            '</div>'
        )

    return (
        '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:10px;'
        'padding:14px 16px;margin:12px 0;">'
        '<div style="font-size:14px;font-weight:700;color:#0F172A;margin-bottom:6px;">'
        '💰 月度 DCA 路由与结构进度</div>'
        f'{dca_section}'
        f'{progress_section}'
        '</div>'
    )


def _render_reminders_and_discipline_html(
    deferred_decisions: list[DecisionLog],
    discipline_note: str,
    ips_warnings: list[str],
) -> str:
    items_html = ""
    unique_deferred: list[DecisionLog] = []
    seen_keys: set[tuple[str, str]] = set()
    for d in deferred_decisions:
        key = (d.symbol.upper(), (d.reminder_condition or "").strip())
        if key not in seen_keys:
            seen_keys.add(key)
            unique_deferred.append(d)
    if unique_deferred:
        li = "".join(
            f'<li style="margin:3px 0;"><strong>{escape(d.symbol)}</strong>：'
            f'{escape(d.reminder_condition or "待复评")}</li>'
            for d in unique_deferred[:5]
        )
        items_html = (
            '<div style="margin-bottom:8px;">'
            '<div style="font-size:12px;font-weight:600;color:#334155;">待复评决策提醒：</div>'
            f'<ul style="margin:4px 0 0 18px;padding:0;font-size:12px;color:#475569;">{li}</ul>'
            '</div>'
        )
    ips_html = ""
    if ips_warnings:
        warn_text = "；".join(ips_warnings)
        ips_html = (
            f'<p style="margin:0 0 8px 0;font-size:12px;color:#92400E;">'
            f'<strong>存量 IPS 提示：</strong>{escape(warn_text)}</p>'
        )

    return (
        '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:10px;'
        'padding:14px 16px;margin:12px 0;">'
        '<div style="font-size:14px;font-weight:700;color:#0F172A;margin-bottom:6px;">'
        '🧭 决策待办与纪律提醒</div>'
        f'{items_html}'
        f'{ips_html}'
        f'<p style="margin:0;font-size:12px;color:#475569;line-height:1.5;">'
        f'{escape(discipline_note)}</p>'
        '</div>'
    )


def _render_review_triggers_html(knowledge_context: KnowledgeContext | None) -> str:
    if knowledge_context is None or not knowledge_context.review_triggers:
        return ""
    has_warning = any(t.severity == "warning" for t in knowledge_context.review_triggers)
    bg = "#FEF2F2" if has_warning else "#FFFBEB"
    border = "#DC2626" if has_warning else "#D97706"
    fg = "#991B1B" if has_warning else "#92400E"
    items = "".join(
        f'<li style="margin:3px 0;">{escape(t.message)}</li>'
        for t in knowledge_context.review_triggers
    )
    return (
        f'<div style="background:{bg};border:1px solid #E2E8F0;border-left:4px solid {border};'
        'border-radius:10px;padding:12px 16px;margin:12px 0;">'
        f'<div style="font-size:13px;font-weight:700;color:{fg};">'
        '🔔 复盘触发与例外唤醒提醒（Review Triggers）</div>'
        f'<ul style="margin:6px 0 0 18px;padding:0;font-size:12px;color:#334155;">{items}</ul>'
        '</div>'
    )


def _render_active_overrides_html(
    knowledge_context: KnowledgeContext | None,
    pdi_result: PDIRunResult,
) -> str:
    if knowledge_context is None or not knowledge_context.active_overrides:
        return ""
    rec_by_sym = {r.symbol.upper(): r for r in pdi_result.recommendations}
    items_html: list[str] = []
    for ov in knowledge_context.active_overrides:
        rec = rec_by_sym.get(ov.symbol.upper())
        obj_act = rec.display_signal if rec is not None else "N/A"
        items_html.append(
            f'<li style="margin:4px 0;"><strong>{escape(ov.symbol)}</strong> '
            f'<code>{escape(ov.override_id)}</code> · 客观信号 <strong>{escape(obj_act)}</strong>'
            f'（静默中，剩余 {ov.days_remaining} 天，至 {ov.expires_at.isoformat()}）：'
            f'{escape(ov.reason)}</li>'
        )
    cnt = len(knowledge_context.active_overrides)
    return (
        '<details style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:10px;'
        'padding:12px 16px;margin:12px 0;">'
        '<summary style="cursor:pointer;font-size:13px;font-weight:700;color:#334155;">'
        f'🔇 Active Overrides（已认知例外静默中 · {cnt} 条）</summary>'
        f'<ul style="margin:8px 0 0 18px;padding:0;font-size:12px;color:#475569;">'
        f'{"".join(items_html)}</ul>'
        '</details>'
    )


def _render_knowledge_notes_html(
    knowledge_context: KnowledgeContext | None,
    core_symbols: list[str],
) -> str:
    if knowledge_context is None:
        return ""
    items: list[str] = []
    for sym in core_symbols:
        dossier = knowledge_context.dossier_summaries.get(sym.upper())
        if dossier is None or not dossier.one_line_thesis:
            continue
        items.append(
            f'<li style="margin:3px 0;"><strong>{escape(sym)}</strong> — '
            f'论点：{escape(dossier.one_line_thesis)}</li>'
        )
    if not items:
        return ""
    return (
        '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:10px;'
        'padding:12px 16px;margin:12px 0;">'
        '<div style="font-size:13px;font-weight:700;color:#0F172A;margin-bottom:6px;">'
        '📚 标的档案上下文（Dossiers）</div>'
        f'<ul style="margin:4px 0 0 18px;padding:0;font-size:12px;color:#475569;">'
        f'{"".join(items)}</ul>'
        '</div>'
    )


def _sanitize_dashboard_url(dashboard_url: str | None) -> str | None:
    if not dashboard_url:
        return None
    cleaned = dashboard_url.strip()
    if cleaned.startswith(("https://", "http://")):
        return cleaned
    return None


def _render_dashboard_cta_html(dashboard_url: str | None) -> str:
    safe_url = _sanitize_dashboard_url(dashboard_url)
    if safe_url is None:
        return ""
    return (
        '<div style="margin-top:10px;text-align:center;">'
        f'<a href="{escape(safe_url, quote=True)}" target="_blank" rel="noopener noreferrer" '
        'style="display:inline-block;background:#2563EB;color:#FFFFFF;text-decoration:none;'
        'font-size:12px;font-weight:700;padding:8px 16px;border-radius:8px;">'
        '📊 打开实时 Google Sheets 看板 →</a></div>'
    )


def _render_tax_saving_html(tax_report: RobinhoodTaxReport | None) -> str:
    """Render 1-line calm summary (Jan-Oct) or full tax-saving card when triggered."""
    if tax_report is None:
        return ""

    def _signed_fmt(val: Decimal) -> str:
        sign = "+" if val > 0 else ("-" if val < 0 else "")
        return f"{sign}${abs(val):,.2f}"

    # Smart noise reduction: 1-line summary when no notable tax event or year-end window
    if not tax_report.should_expand_in_email:
        opt_cnt = tax_report.option_closed_count + tax_report.option_expired_count
        opt_txt = f" + 期权 {opt_cnt} 笔" if opt_cnt > 0 else ""
        return (
            '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-left:4px solid #0F766E;'
            'border-radius:8px;padding:9px 14px;margin:12px 0;font-size:12px;color:#334155;">'
            f'🧾 <strong>{tax_report.tax_year} RH 税务巡检</strong>：'
            f'卖出 {tax_report.ytd_sell_count} 笔（{_fmt_usd(tax_report.ytd_net_proceeds_usd)}'
            f'{opt_txt}） · 已实现净盈亏 '
            f'<strong>{escape(_signed_fmt(tax_report.net_realized_gain_loss_usd))}</strong> · '
            f'可收割浮亏池 {_fmt_usd(tax_report.total_unrealized_losses_usd)}'
            ' <span style="color:#64748B;">（详情见 Tax_Saving Tab）</span>'
            '</div>'
        )

    days_left = tax_report.days_left_in_tax_year
    if days_left <= 14:
        badge_bg, badge_fg = "#FEE2E2", "#991B1B"
        badge_txt = f"距年底 {days_left} 天"
    elif days_left <= 60:
        badge_bg, badge_fg = "#FEF3C7", "#92400E"
        badge_txt = f"距年底 {days_left} 天"
    else:
        badge_bg, badge_fg = "#DBEAFE", "#1E40AF"
        badge_txt = "事件触发展开"

    accent = "#DC2626" if (tax_report.wash_sale_count > 0 or days_left <= 14) else "#0F766E"

    if tax_report.has_incomplete_data:
        net_gl_str = f"{_signed_fmt(tax_report.net_realized_gain_loss_usd)}*"
        net_gl_sub = f"成本覆盖 {tax_report.basis_coverage_pct}%"
        net_gl_color = "#92400E"
        tax_owed_val = "待补齐(暂估)"
    else:
        net_gl_str = _signed_fmt(tax_report.net_realized_gain_loss_usd)
        net_gl_sub = (
            f"ST {_signed_fmt(tax_report.realized_st_gain_loss_usd)} · "
            f"LT {_signed_fmt(tax_report.realized_lt_gain_loss_usd)}"
        )
        net_gl_color = "#166534" if tax_report.net_realized_gain_loss_usd <= 0 else "#B91C1C"
        tax_owed_val = _fmt_usd(tax_report.estimated_tax_owed_usd)

    alert_html = ""
    if tax_report.has_incomplete_data or tax_report.wash_sale_count > 0:
        notes: list[str] = []
        if tax_report.has_incomplete_data:
            notes.append(
                f"数据待补齐（成本覆盖率 {tax_report.basis_coverage_pct}%）："
                "请运行 sync-robinhood 修复缺少 symbol 或漏同步的应税账户流水。"
            )
        if tax_report.wash_sale_count > 0:
            ira_tag = (
                f"（含 {tax_report.wash_sale_ira_permanent_count} 笔 IRA 永久失效风险）"
                if tax_report.wash_sale_ira_permanent_count > 0
                else ""
            )
            notes.append(
                f"疑似洗售 {tax_report.wash_sale_count} 笔{ira_tag}，"
                f"保守已剔除抵扣 {_fmt_usd(tax_report.wash_sale_disallowed_loss_usd)}"
                f"（原始净盈亏 {_signed_fmt(tax_report.raw_net_realized_gain_loss_usd)}）。"
            )
        alert_html = (
            '<div style="background:#FFFBEB;border:1px solid #FDE68A;border-left:3px solid #D97706;'
            'border-radius:6px;padding:7px 10px;margin:8px 0;font-size:11px;color:#92400E;'
            'line-height:1.45;">'
            f'{"<br>".join(escape(n) for n in notes)}</div>'
        )

    sym_strip_html = ""
    if tax_report.symbol_summaries:
        top_syms = [
            f"{s.symbol}({_fmt_usd(s.net_proceeds_usd)})"
            for s in tax_report.symbol_summaries[:5]
            if s.symbol != "UNKNOWN"
        ]
        if top_syms:
            sym_strip_html = (
                '<div style="margin-top:6px;font-size:11px;color:#475569;">'
                f'<strong>主要卖出标的：</strong>{escape(" · ".join(top_syms))}</div>'
            )

    paired_html = ""
    if tax_report.paired_tax_plan is not None:
        plan = tax_report.paired_tax_plan
        paired_html = (
            '<div style="background:#F0FDFA;border:1px solid #99F6E4;border-radius:6px;'
            'padding:7px 10px;margin:8px 0;font-size:11px;color:#115E59;line-height:1.45;">'
            f'💡 <strong>一体化配对方案</strong>：{escape(plan.summary)}'
            f'（综合省税约 {_fmt_usd(plan.net_estimated_tax_saving_usd)}）</div>'
        )

    action_items_html = ""
    if tax_report.actions:
        li_rows: list[str] = []
        for act in tax_report.actions[:4]:
            if act.priority.value == "HIGH":
                p_bg, p_fg = "#FEE2E2", "#991B1B"
            elif act.priority.value == "MEDIUM":
                p_bg, p_fg = "#FEF3C7", "#92400E"
            else:
                p_bg, p_fg = "#E2E8F0", "#334155"
            imp = f" · 约 {_fmt_usd(act.impact_usd)}" if act.impact_usd is not None else ""
            li_rows.append(
                '<li style="margin:4px 0;line-height:1.4;">'
                f'<span style="background:{p_bg};color:{p_fg};font-size:10px;font-weight:700;'
                f'padding:1px 5px;border-radius:4px;">{escape(act.priority.value)}</span> '
                f'<strong>{escape(act.title)}</strong>'
                f'<span style="color:#0F766E;font-weight:600;">{escape(imp)}</span><br>'
                f'<span style="color:#64748B;font-size:11px;">{escape(act.detail)}</span></li>'
            )
        action_items_html = (
            '<div style="margin-top:8px;">'
            '<div style="font-size:12px;font-weight:700;color:#334155;margin-bottom:3px;">'
            '省税行动清单：</div>'
            f'<ul style="margin:0;padding-left:16px;font-size:12px;color:#0F172A;">'
            f'{"".join(li_rows)}</ul></div>'
        )

    harvest_table_html = ""
    show_harvest = bool(
        tax_report.harvest_candidates
        and (
            tax_report.loss_harvest_needed_to_break_even_usd > 0
            or tax_report.remaining_3k_deduction_headroom_usd > 0
            or tax_report.prohibited_unrealized_losses_usd < 0
        )
    )
    if show_harvest:
        h_rows: list[str] = []
        for cand in tax_report.harvest_candidates[:5]:
            role_tag = (
                "禁止资产"
                if cand.is_prohibited
                else ("Core" if cand.is_core_etf else "卫星")
            )
            if cand.wash_sale_risk:
                note = "近30天有买入/洗售"
            elif cand.cross_rh_held_accounts:
                note = "RH他户重叠(防DRIP)"
            elif cand.cross_broker_held_in_fidelity:
                note = "Fidelity有持仓"
            else:
                note = "可评估"
            h_rows.append(
                '<tr style="border-bottom:1px solid #F1F5F9;">'
                f'<td style="padding:4px;font-size:11px;font-weight:700;color:#0F172A;">'
                f'{escape(cand.symbol)}</td>'
                f'<td style="padding:4px;font-size:10px;color:#475569;">{escape(role_tag)}</td>'
                f'<td style="padding:4px;font-size:11px;color:#B91C1C;text-align:right;">'
                f'-${abs(cand.unrealized_loss_usd):,.0f}</td>'
                f'<td style="padding:4px;font-size:11px;color:#15803D;text-align:right;">'
                f'${cand.estimated_tax_saving_usd:,.0f}</td>'
                f'<td style="padding:4px;font-size:10px;color:#64748B;">{escape(note)}</td>'
                '</tr>'
            )
        harvest_table_html = (
            '<div style="margin-top:8px;padding-top:8px;border-top:1px solid #F1F5F9;">'
            '<div style="font-size:11px;font-weight:700;color:#334155;margin-bottom:4px;">'
            'Top 5 优先收割浮亏标的（Robinhood 应税账户）</div>'
            '<table width="100%" cellpadding="0" cellspacing="0" border="0">'
            '<thead><tr style="border-bottom:1px solid #E2E8F0;color:#64748B;font-size:10px;">'
            '<th align="left" style="padding:3px 4px;">代码</th>'
            '<th align="left" style="padding:3px 4px;">角色</th>'
            '<th align="right" style="padding:3px 4px;">浮亏($)</th>'
            '<th align="right" style="padding:3px 4px;">预计省税</th>'
            '<th align="left" style="padding:3px 4px;">洗售/备注</th>'
            '</tr></thead>'
            f'<tbody>{"".join(h_rows)}</tbody></table></div>'
        )

    opt_cnt = tax_report.option_closed_count + tax_report.option_expired_count
    sell_sub = f"{tax_report.ytd_sell_count} 笔" + (f" · 期权{opt_cnt}" if opt_cnt > 0 else "")

    return (
        f'<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-left:4px solid {accent};'
        'border-radius:10px;padding:14px 16px;margin:12px 0;">'
        '<table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td style="font-size:14px;font-weight:700;color:#0F172A;">'
        f'🧾 Robinhood 年度税务与省税行动（{tax_report.tax_year} YTD）</td>'
        f'<td align="right"><span style="background:{badge_bg};color:{badge_fg};font-size:10px;'
        f'font-weight:700;padding:2px 8px;border-radius:999px;">{escape(badge_txt)}</span></td>'
        '</tr></table>'
        '<table width="100%" cellpadding="6" cellspacing="0" border="0" '
        'style="background:#F8FAFC;border-radius:8px;text-align:center;margin-top:8px;"><tr>'
        f'<td style="width:25%;font-size:10px;color:#64748B;">本年卖出<br>'
        f'<strong style="font-size:12px;color:#0F172A;">{_fmt_usd(tax_report.ytd_net_proceeds_usd)}'
        f'</strong><br>{escape(sell_sub)}</td>'
        f'<td style="width:25%;font-size:10px;color:#64748B;">已实现净盈亏<br>'
        f'<strong style="font-size:12px;color:{net_gl_color};">{escape(net_gl_str)}</strong><br>'
        f'<span style="font-size:9px;">{escape(net_gl_sub)}</span></td>'
        f'<td style="width:25%;font-size:10px;color:#64748B;">预计税负 / 可省<br>'
        '<strong style="font-size:12px;color:#0F172A;">'
        f'{escape(tax_owed_val)}</strong><br>'
        '<span style="color:#15803D;">'
        f'省 {_fmt_usd(tax_report.max_potential_tax_saving_usd)}</span></td>'
        f'<td style="width:25%;font-size:10px;color:#64748B;">可收割浮亏池<br>'
        f'<strong style="font-size:12px;color:#B91C1C;">'
        f'{_fmt_usd(tax_report.total_unrealized_losses_usd)}</strong><br>'
        '<span style="font-size:9px;">'
        f'禁止资产 {_fmt_usd(tax_report.prohibited_unrealized_losses_usd)}</span></td>'
        '</tr></table>'
        f'{sym_strip_html}'
        f'{alert_html}'
        f'{paired_html}'
        f'{action_items_html}'
        f'{harvest_table_html}'
        '<div style="margin-top:8px;font-size:10px;color:#94A3B8;">'
        '※ 基于 FIFO 批次与加州综合税率估算（洗售保守已剔除抵扣），仅供参考；'
        '报税请以券商年度 Form 1099-B 为准。'
        '</div></div>'
    )


def _build_tax_saving_text(tax_report: RobinhoodTaxReport | None) -> list[str]:
    if tax_report is None:
        return []
    if not tax_report.should_expand_in_email:
        return [
            "",
            (
                f"Robinhood {tax_report.tax_year} 税务巡检：卖出 {tax_report.ytd_sell_count} 笔 / "
                f"净额 {_fmt_usd(tax_report.ytd_net_proceeds_usd)} | "
                f"净盈亏 {_fmt_usd(tax_report.net_realized_gain_loss_usd)} | "
                f"浮亏池 {_fmt_usd(tax_report.total_unrealized_losses_usd)}"
            ),
        ]
    days_left = tax_report.days_left_in_tax_year
    st_txt = _fmt_usd(tax_report.realized_st_gain_loss_usd)
    lt_txt = _fmt_usd(tax_report.realized_lt_gain_loss_usd)
    tax_str = (
        f"待补齐(暂估 {_fmt_usd(tax_report.estimated_tax_owed_usd)})"
        if tax_report.has_incomplete_data
        else _fmt_usd(tax_report.estimated_tax_owed_usd)
    )
    lines = [
        "",
        f"Robinhood 年度税务与省税行动（{tax_report.tax_year} YTD · 距年底 {days_left} 天）：",
        (
            f"- 本年卖出: {tax_report.ytd_sell_count} 笔 / "
            f"净额 {_fmt_usd(tax_report.ytd_net_proceeds_usd)} "
            f"| 成本覆盖: {tax_report.basis_coverage_pct}%"
        ),
        (
            f"- 已实现净盈亏(洗售调整后): {_fmt_usd(tax_report.net_realized_gain_loss_usd)} "
            f"(ST {st_txt} / LT {lt_txt})"
        ),
        (
            f"- 预计税负: {tax_str} | "
            f"最大可省税额: {_fmt_usd(tax_report.max_potential_tax_saving_usd)} | "
            f"可收割浮亏池: {_fmt_usd(tax_report.total_unrealized_losses_usd)}"
        ),
    ]
    if tax_report.wash_sale_count > 0:
        lines.append(
            f"- 疑似洗售: {tax_report.wash_sale_count} 笔 "
            f"(保守已剔除抵扣 {_fmt_usd(tax_report.wash_sale_disallowed_loss_usd)})"
        )
    if tax_report.paired_tax_plan is not None:
        lines.append(f"- 一体化配对方案: {tax_report.paired_tax_plan.summary}")
    for act in tax_report.actions[:4]:
        lines.append(f"  * [{act.priority.value}] {act.title}: {act.detail}")
    return lines


def generate_daily_briefing(
    snapshot: PortfolioSnapshot,
    pdi_result: PDIRunResult,
    constitution: InvestmentConstitution,
    *,
    dca_plan: DCARoutingPlan | None = None,
    rebalance_report: RebalanceReport | None = None,
    shield_plan: ShieldDeploymentPlan | None = None,
    previous_nlv: Decimal | None = None,
    previous_as_of: datetime | None = None,
    deferred_decisions: list[DecisionLog] | None = None,
    knowledge_context: KnowledgeContext | None = None,
    decision_snapshot: PortfolioSnapshot | None = None,
    index_valuations: list[IndexValuationSnapshot] | None = None,
    dashboard_url: str | None = None,
    tax_report: RobinhoodTaxReport | None = None,
) -> BriefingDocument:
    """Render a 30-second Chinese executive daily briefing with smart 3-tier escalation."""
    safe_dashboard_url = _sanitize_dashboard_url(dashboard_url)
    dashboard_cta_html = _render_dashboard_cta_html(safe_dashboard_url)
    non_decision_broker_set = {
        b.strip().lower()
        for b in constitution.confirmed_baseline.non_decision_brokers
        if b.strip()
    }
    auto_decision_snap, non_decision_nlv = split_non_decision_from_snapshot(
        snapshot,
        non_decision_brokers=non_decision_broker_set,
    )
    effective_decision_snapshot = (
        decision_snapshot if decision_snapshot is not None else auto_decision_snap
    )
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
    pending_deferred = [
        d
        for d in (deferred_decisions or [])
        if d.decision_state == DecisionState.DEFERRED_WITH_REMINDER
    ]

    # --- Tier 0: P0 Data Quality Blocked ---
    if pdi_result.blocked_by_dq:
        subject = f"🛑 [P0 阻断] 投资晨报 ({date_label}) · 数据质量拦截"
        reasons = "\n".join(f"- {r}" for r in pdi_result.dq_block_reasons)
        text_cta = f"\n\n实时看板：{safe_dashboard_url}" if safe_dashboard_url else ""
        text_body = (
            f"Personal Investment Agent — 每日晨报 ({date_label})\n"
            f"Active Brokers: {active_brokers} | Basis Dates: {basis_str}\n\n"
            "P0 DATA QUALITY GATE BLOCKED FORMAL RECOMMENDATIONS:\n"
            f"{reasons}\n\n"
            f"请先重新同步券商持仓或刷新行情后再做操作决策。{text_cta}"
        )
        html_reasons = "".join(
            f'<li style="margin:4px 0;">{escape(r)}</li>' for r in pdi_result.dq_block_reasons
        )
        html_body = (
            '<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;'
            'background:#F8FAFC;padding:20px;color:#0F172A;">'
            '<div style="max-width:640px;margin:0 auto;background:#FEF2F2;'
            'border:1px solid #FECACA;border-left:4px solid #DC2626;border-radius:10px;'
            'padding:18px 20px;">'
            f'<h2 style="margin:0 0 8px 0;font-size:16px;color:#991B1B;">'
            f'🛑 P0 数据质量门禁阻断（{escape(date_label)}）</h2>'
            f'<p style="margin:0 0 10px 0;font-size:12px;color:#475569;">'
            f'活跃券商：{escape(active_brokers)} | 基准日：{escape(basis_str)}</p>'
            f'<ul style="margin:0;padding-left:18px;font-size:13px;color:#7F1D1D;">'
            f'{html_reasons}</ul>'
            f'{dashboard_cta_html}'
            '</div></div>'
        )
        return BriefingDocument(
            as_of=snapshot.as_of,
            is_no_action=False,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
        )

    # --- Compute core focus symbols, NLV delta, and smart escalation ---
    core_symbols, core_etfs = _select_core_symbols(effective_decision_snapshot, constitution)
    core_set = set(core_symbols)
    suppressed_syms = (
        {ov.symbol.upper() for ov in knowledge_context.active_overrides}
        if knowledge_context is not None
        else set()
    )
    woken_overrides = (
        list(knowledge_context.woken_overrides) if knowledge_context is not None else []
    )

    decision_basis_dates = {
        k: v
        for k, v in snapshot.broker_basis_dates.items()
        if k.lower() not in non_decision_broker_set
    }
    stale_brokers = find_stale_broker_snapshots(
        decision_basis_dates,
        reference_date=snapshot.as_of.date(),
        max_age_days=30,
    )
    observation_mode = bool(stale_brokers)

    circuit_breakers = [
        rec
        for rec in pdi_result.recommendations
        if rec.satellite_gate == SatelliteGateStatus.CIRCUIT_BREAKER_HOLD
    ]
    kill_exits = [
        rec
        for rec in pdi_result.recommendations
        if rec.satellite_gate == SatelliteGateStatus.EXIT_KILL_CRITERIA
    ]
    trim_signals = [
        rec
        for rec in pdi_result.recommendations
        if rec.satellite_gate == SatelliteGateStatus.PROFIT_TAKE_TRIM
    ]
    core_green_buys = [
        rec
        for rec in pdi_result.recommendations
        if (rec.symbol.upper() in core_set or rec.is_watchlist)
        and rec.is_buy_signal
        and not rec.active_override_id
        and rec.symbol.upper() not in suppressed_syms
    ]
    shield_triggered = bool(effective_shield and effective_shield.is_actionable_deployment)
    urgent_attention = bool(
        (not observation_mode)
        and (
            circuit_breakers
            or kill_exits
            or trim_signals
            or core_green_buys
            or pdi_result.drawdown_review_triggered
            or woken_overrides
        )
    )
    is_no_action = not shield_triggered and not urgent_attention

    # NLV delta vs previous snapshot
    delta_usd: Decimal | None = None
    delta_pct: Decimal | None = None
    delta_subject_str = ""
    delta_badge_html = ""
    if previous_nlv is not None and previous_nlv > Decimal("0"):
        delta_usd = (snapshot.net_liquidation_value - previous_nlv).quantize(Decimal("0.01"))
        delta_pct = ((delta_usd / previous_nlv) * Decimal("100")).quantize(Decimal("0.01"))
        sign = "+" if delta_usd >= 0 else ""
        delta_subject_str = f" ({sign}{delta_pct:.1f}%)"
        delta_color = "#166534" if delta_usd >= 0 else "#B91C1C"
        prev_label = previous_as_of.date().isoformat() if previous_as_of else "上期"
        delta_badge_html = (
            f'<div style="font-size:11px;color:{delta_color};margin-top:2px;">'
            f'较 {escape(prev_label)} {sign}{_fmt_usd(delta_usd)} ({sign}{delta_pct:.2f}%)</div>'
        )

    nlv_k = _fmt_k(snapshot.net_liquidation_value)
    voo_dd_str = ""
    if (
        effective_shield is not None
        and effective_shield.benchmark.drawdown_ath_pct is not None
    ):
        bm = effective_shield.benchmark.benchmark_symbol
        voo_dd_str = f" · {bm}距ATH回撤 {effective_shield.benchmark.drawdown_ath_pct:.1f}%"

    # 3-Tier Smart Subject Line (plus 30d Observation Downgrade)
    if shield_triggered and effective_shield is not None:
        tier_tag = effective_shield.regime.value.replace("DEPLOY_", "")
        subject = (
            f"🔥 [护盾部署 {tier_tag}] 投资晨报 · 建议部署 "
            f"{_fmt_usd(effective_shield.recommended_deploy_usd)} · NLV {nlv_k}"
        )
        banner_bg, banner_border, banner_fg = "#FEF2F2", "#DC2626", "#991B1B"
        banner_title = f"🔥 护盾阶梯部署触发（{tier_tag}）— 建议人工复核执行"
        banner_sub = effective_shield.headline
    elif observation_mode:
        stale_desc = "、".join(f"{b}({age}天)" for b, _, age in stale_brokers)
        subject = f"🔭 [观察模式 · 快照超30天未校准] NLV {nlv_k}{delta_subject_str} · 暂停买卖卡"
        banner_bg, banner_border, banner_fg = "#F8FAFC", "#64748B", "#334155"
        banner_title = f"🔭 观察简报模式 — 持仓快照超 30 天未校准（{stale_desc}）"
        banner_sub = (
            "为防止基于过时持仓误报买卖建议，今日已自动暂停个股/仓位行动卡；"
            "请先同步最新券商持仓或 Fidelity CSV。"
        )
    elif urgent_attention:
        reasons_short: list[str] = []
        if circuit_breakers:
            cb_syms = "/".join(r.symbol for r in circuit_breakers)
            reasons_short.append(f"{cb_syms} 熔断告警")
        if kill_exits:
            kc_syms = "/".join(r.symbol for r in kill_exits)
            reasons_short.append(f"{kc_syms} 证伪清仓")
        if trim_signals:
            tr_syms = "/".join(r.symbol for r in trim_signals)
            reasons_short.append(f"{tr_syms} 止盈减仓")
        if core_green_buys:
            syms = "/".join(r.symbol for r in core_green_buys)
            reasons_short.append(f"{syms} 绿灯买区")
        if woken_overrides:
            w_syms = "/".join(w.symbol for w in woken_overrides)
            reasons_short.append(f"{w_syms} 例外唤醒")
        if pdi_result.drawdown_review_triggered:
            reasons_short.append("回撤复盘触发")
        reason_str = " · ".join(reasons_short)
        subject = f"⚡ [今日需关注] NLV {nlv_k}{delta_subject_str} · {reason_str}"
        banner_bg, banner_border, banner_fg = "#FFFBEB", "#D97706", "#92400E"
        banner_title = f"⚡ 今日需关注：{reason_str}"
        banner_sub = "核心标的触发高优先级信号或例外唤醒，请结合下方简表与 5 问挑战决策。"
    else:
        dca_amt = constitution.get_parameter_decimal("dca_amount_usd")
        dca_freq = constitution.parameters["dca_frequency"].value
        subject = f"✅ [常规巡检] NLV {nlv_k}{delta_subject_str}{voo_dd_str} · 护盾正常"
        banner_bg, banner_border, banner_fg = "#F0FDF4", "#16A34A", "#166534"
        banner_title = "✅ 今日无需操作 — 组合健康，维持既定定投纪律"
        banner_sub = f"No Action Required · 维持既定 DCA 计划 (${dca_amt}/{dca_freq})。"

    staleness_warning = _compute_staleness_warning(snapshot)
    discipline_note = _build_discipline_note(effective_shield, pdi_result)

    # --- Build HTML Body ---
    staleness_html = (
        f'<div style="margin-top:8px;padding:7px 10px;background:#FFFBEB;'
        f'border:1px solid #FDE68A;border-radius:6px;font-size:11px;color:#92400E;">'
        f'⏰ {escape(staleness_warning)}</div>'
        if staleness_warning
        else ""
    )

    k401_scope_html = (
        f'<div style="margin-top:8px;padding:6px 10px;background:#FFFBEB;'
        f'border:1px solid #FDE68A;border-radius:6px;font-size:11px;color:#92400E;">'
        f'📌 概览含非决策账户 {_fmt_usd(non_decision_nlv)}；以下核心仓位、DCA 与风控决策仅计入可交易账户 '
        f'<strong>{_fmt_usd(effective_decision_snapshot.net_liquidation_value)}</strong>。</div>'
        if non_decision_nlv > Decimal("0")
        else ""
    )

    top_card_html = (
        '<div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:10px;'
        'padding:16px;margin-bottom:12px;">'
        '<table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
        '<td style="font-size:16px;font-weight:700;color:#0F172A;">'
        f'📊 投资晨报 · {escape(date_label)}</td>'
        '<td align="right"><span style="background:#0F172A;color:#FFFFFF;font-size:10px;'
        'font-weight:600;padding:3px 8px;border-radius:999px;">'
        f'{escape(constitution.execution_mode)}</span></td>'
        '</tr></table>'
        f'<div style="margin:10px 0 12px 0;padding:10px 12px;background:{banner_bg};'
        f'border-left:4px solid {banner_border};border-radius:6px;">'
        f'<div style="font-size:13px;font-weight:700;color:{banner_fg};">'
        f'{escape(banner_title)}</div>'
        f'<div style="font-size:12px;color:#334155;margin-top:3px;">{escape(banner_sub)}</div>'
        '</div>'
        '<table width="100%" cellpadding="8" cellspacing="0" border="0" '
        'style="background:#F8FAFC;border-radius:8px;text-align:center;"><tr>'
        f'<td style="width:34%;"><div style="font-size:11px;color:#64748B;">总净值 (NLV)</div>'
        f'<div style="font-size:16px;font-weight:700;color:#0F172A;">'
        f'{_fmt_usd(snapshot.net_liquidation_value)}</div>{delta_badge_html}</td>'
        f'<td style="width:33%;"><div style="font-size:11px;color:#64748B;">持仓市值</div>'
        f'<div style="font-size:16px;font-weight:700;color:#0F172A;">'
        f'{_fmt_usd(snapshot.invested_value)}</div></td>'
        f'<td style="width:33%;"><div style="font-size:11px;color:#64748B;">现金 / SGOV</div>'
        f'<div style="font-size:16px;font-weight:700;color:#0F172A;">'
        f'{_fmt_usd(snapshot.total_cash)}</div></td>'
        '</tr></table>'
        f'{k401_scope_html}'
        f'<div style="margin-top:8px;font-size:11px;color:#64748B;">'
        f'P0 数据质量：<strong>{escape(snapshot.dq_report.status.value.upper())}</strong> | '
        f'活跃券商：{escape(active_brokers)} | 基准日：{escape(basis_str or "N/A")}</div>'
        f'{staleness_html}'
        f'{dashboard_cta_html}'
        '</div>'
    )

    p1_alerts_html = ""
    if pdi_result.p1_alerts:
        p1_items = "".join(
            f'<li style="margin:3px 0;"><strong>[{escape(a.alert_type)}]</strong> '
            f'{escape(a.message)}</li>'
            for a in pdi_result.p1_alerts
        )
        p1_alerts_html = (
            '<div style="background:#FEF2F2;border:1px solid #FECACA;border-left:4px solid #DC2626;'
            'border-radius:10px;padding:12px 16px;margin:12px 0;">'
            '<div style="font-size:13px;font-weight:700;color:#991B1B;margin-bottom:4px;">'
            '🚨 P1 硬风控独立告警条（不覆盖熔断信号）</div>'
            f'<ul style="margin:4px 0 0 18px;padding:0;font-size:12px;color:#7F1D1D;">'
            f'{p1_items}</ul>'
            '</div>'
        )

    accounts_html = _render_accounts_breakdown_html(
        snapshot,
        non_decision_brokers=non_decision_broker_set,
    )
    triggers_html = _render_review_triggers_html(knowledge_context)
    tax_html = _render_tax_saving_html(tax_report)
    countdown_days = constitution.tax_profile.year_end_countdown_days
    tax_urgent_top = bool(
        tax_report is not None
        and 0 <= tax_report.days_left_in_tax_year <= countdown_days
        and any(a.priority.value == "HIGH" for a in tax_report.actions)
    )
    tax_top_html = tax_html if tax_urgent_top else ""
    tax_bottom_html = "" if tax_urgent_top else tax_html
    shield_html = _render_shield_html(effective_shield)
    index_val_html = _render_index_valuations_html(index_valuations)
    core_html = _render_core_holdings_html(
        effective_decision_snapshot,
        pdi_result,
        rebalance_report,
        core_symbols,
        core_etfs,
        observation_mode=observation_mode,
    )
    watchlist_html = _render_watchlist_html(pdi_result, observation_mode=observation_mode)
    overrides_html = _render_active_overrides_html(knowledge_context, pdi_result)
    knowledge_notes_html = _render_knowledge_notes_html(knowledge_context, core_symbols)
    dca_html = _render_dca_and_progress_html(dca_plan, rebalance_report)
    reminders_html = _render_reminders_and_discipline_html(
        pending_deferred, discipline_note, pdi_result.ips_warnings
    )

    html_body = (
        '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1.0"></head>'
        '<body style="margin:0;padding:16px;background:#F1F5F9;'
        'font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
        'color:#0F172A;">'
        '<div style="max-width:640px;margin:0 auto;">'
        f'{top_card_html}'
        f'{accounts_html}'
        f'{p1_alerts_html}'
        f'{triggers_html}'
        f'{tax_top_html}'
        f'{shield_html}'
        f'{index_val_html}'
        f'{core_html}'
        f'{watchlist_html}'
        f'{overrides_html}'
        f'{knowledge_notes_html}'
        f'{dca_html}'
        f'{tax_bottom_html}'
        f'{reminders_html}'
        '<div style="text-align:center;font-size:11px;color:#94A3B8;margin-top:14px;">'
        'Personal Investment Agent · RECOMMEND_ONLY（不自动下单，所有操作需人工复核）'
        '</div></div></body></html>'
    )

    # --- Build Clean Plain-Text Fallback ---
    dca_amt = constitution.get_parameter_decimal("dca_amount_usd")
    dca_freq = constitution.parameters["dca_frequency"].value
    text_lines = [
        f"Personal Investment Agent — 投资晨报 ({date_label})",
        f"Execution Mode: {constitution.execution_mode} (Recommend Only)",
        f"状态：{banner_title}",
    ]
    if is_no_action and not observation_mode:
        text_lines.append(
            f"No Action Required — 组合健康，维持既定 DCA 计划 (${dca_amt}/{dca_freq})."
        )
    elif observation_mode:
        text_lines.append("观察模式：持仓快照超 30 天未校准，已暂停买卖行动卡。")
    text_lines.extend(
        [
            f"NLV: {_fmt_usd(snapshot.net_liquidation_value)}{delta_subject_str} | "
            f"持仓: {_fmt_usd(snapshot.invested_value)} | 现金: {_fmt_usd(snapshot.total_cash)}",
            f"Active Brokers: {active_brokers} | Basis Dates: {basis_str} | "
            f"Data Quality: {snapshot.dq_report.status.value}",
        ]
    )
    if staleness_warning:
        text_lines.append(f"提示：{staleness_warning}")

    if index_valuations:
        text_lines.append("")
        text_lines.append("宽基指数估值温度计（Display-Only，仅作参考，不改变定投与护盾纪律）：")
        for iv in index_valuations:
            eff_p = iv.effective_percentile_pct
            pct_t = f"{eff_p:.1f}%" if eff_p is not None else "N/A"
            if iv.valuation_method == "dividend_yield_percentile":
                yld_t = (
                    f"{iv.dividend_yield_ttm_pct:.2f}%"
                    if iv.dividend_yield_ttm_pct is not None
                    else "N/A"
                )
                metric_txt = f"TTM 股息率 {yld_t}"
            else:
                pe_t = f"{iv.pe_ttm:.2f}" if iv.pe_ttm is not None else "N/A"
                metric_txt = f"TTM P/E {pe_t}"
            band_txt = f" | {iv.compact_price_band}" if iv.compact_price_band else ""
            text_lines.append(
                f"- {iv.name} ({iv.etf_symbol}): {metric_txt} | "
                f"历史分位 {pct_t} [{iv.temperature_zone}]{band_txt}"
            )

    text_lines.extend(
        _build_accounts_breakdown_text(
            snapshot,
            non_decision_brokers=non_decision_broker_set,
        )
    )

    if knowledge_context is not None and knowledge_context.review_triggers:
        text_lines.append("")
        text_lines.append("复盘触发与例外唤醒提醒（Review Triggers）：")
        for t in knowledge_context.review_triggers:
            text_lines.append(f"- {t.message}")

    # Core holdings text summary
    pos_by_sym = {agg.symbol.upper(): agg for agg in snapshot.aggregated_positions}
    rec_by_sym = {rec.symbol.upper(): rec for rec in pdi_result.recommendations}
    text_lines.append("")
    text_lines.append("核心大仓位（Top 5 + 4 Core ETF）：")
    for sym in core_symbols:
        pos = pos_by_sym.get(sym)
        rec = rec_by_sym.get(sym)
        if pos is None and rec is None:
            continue
        act = (
            "观察暂停"
            if observation_mode
            else (rec.display_signal if rec is not None else "待建仓")
        )
        wt = f"{pos.weight_pct:.2f}%" if pos is not None else "0.00%"
        px = _fmt_usd(rec.current_price if rec is not None else pos.market_price if pos else None)
        note = (
            "持仓快照超30天未校准，暂停买卖建议"
            if observation_mode
            else (_concise_rec_note(rec) if rec is not None else "目标 Core ETF")
        )
        text_lines.append(f"- {sym}: {act} | 现价 {px} | 权重 {wt} | {note}")

    if pdi_result.p1_alerts:
        text_lines.append("")
        text_lines.append("P1 硬风控独立告警条：")
        for alert in pdi_result.p1_alerts:
            text_lines.append(f"- [{alert.alert_type}] {alert.message}")

    if knowledge_context is not None and knowledge_context.active_overrides:
        text_lines.append("")
        text_lines.append("Active Overrides（已认知例外静默中）：")
        for ov in knowledge_context.active_overrides:
            text_lines.append(
                f"- {ov.symbol} [{ov.override_id}] (剩余 {ov.days_remaining} 天): {ov.reason}"
            )

    if pending_deferred:
        text_lines.append("")
        text_lines.append("待复评决策提醒：")
        for d in pending_deferred[:5]:
            text_lines.append(f"- {d.symbol}: {d.reminder_condition}")

    text_lines.extend(_build_tax_saving_text(tax_report))

    text_lines.append("")
    text_lines.append(f"纪律提醒：{discipline_note}")
    if safe_dashboard_url:
        text_lines.append(f"实时看板：{safe_dashboard_url}")

    strategy_block = (
        f"\n\n{format_strategy_markdown(dca_plan, rebalance_report, shield_plan=effective_shield)}"
        if (dca_plan is not None and rebalance_report is not None)
        else (f"\n\n{format_shield_markdown(effective_shield)}" if effective_shield else "")
    )
    text_body = "\n".join(text_lines) + strategy_block

    return BriefingDocument(
        as_of=snapshot.as_of,
        is_no_action=is_no_action,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )
