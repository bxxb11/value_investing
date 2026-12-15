"""Structured markdown formatter for PRD v1.3 §9.5 Standard Output Spec."""

from __future__ import annotations

from investment_agent.diagnostics.models import DiagnosticsReport, TickerDiagnostic


def _fmt(val: float | None, suffix: str = "") -> str:
    if val is None:
        return "N/A"
    return f"{val:.2f}{suffix}" if isinstance(val, float) else f"{val}{suffix}"


def _fmt_pct_int(val: float | None) -> str:
    if val is None:
        return "N/A"
    return f"{val:.0f}%"


def _fmt_ver(ver: str) -> str:
    return "剔除版/Clean" if ver == "clean" else "完整版/Raw"


def _format_deep_dive(d: TickerDiagnostic) -> list[str]:
    v = d.valuation
    t = d.technicals
    lines = [f"### {d.symbol}（{v.asset_class} | 现价 ${v.current_price}）— {d.regime_label}"]

    pe5_txt = (
        f"5Y 分位 {_fmt_pct_int(v.pe_5y.percentile)}（中位数 {v.pe_5y.median_pe}，"
        f"±1σ [{v.pe_5y.band_minus_1sigma}, {v.pe_5y.band_plus_1sigma}]）"
        if v.pe_5y and v.pe_5y.percentile is not None
        else "5Y 历史分位 N/A"
    )
    pe10_txt = (
        f"10Y 分位 {_fmt_pct_int(v.pe_10y.percentile)}（中位数 {v.pe_10y.median_pe}）"
        if v.pe_10y and v.pe_10y.percentile is not None
        else "10Y 历史分位 N/A"
    )
    growth_txt = (
        f"{v.implied_growth_pct:+.1f}%"
        if v.implied_growth_pct is not None
        else "N/A"
    )

    lines.append(
        f"- **估值透视（采用 {_fmt_ver(v.recommended_pe_version)}）：** "
        f"TTM P/E={_fmt(v.trailing_pe)} | Forward P/E={_fmt(v.forward_pe)} "
        f"（隐含盈利增速 {growth_txt}）| {pe5_txt} | {pe10_txt}"
    )
    if v.raw_trailing_pe is not None or v.clean_trailing_pe is not None:
        lines.append(
            "- **双口径对照：** "
            f"完整版(Raw) TTM/Fwd={_fmt(v.raw_trailing_pe)}/{_fmt(v.raw_forward_pe)} "
            f"| 剔除版(Clean) TTM/Fwd={_fmt(v.clean_trailing_pe)}/{_fmt(v.clean_forward_pe)}"
        )
    if v.version_recommendation_reason:
        lines.append(f"- **版本选择建议：** {v.version_recommendation_reason}")
    if v.excluded_outliers:
        lines.append("- **被剔除异常成分股解读：**")
        for out in v.excluded_outliers:
            lines.append(
                f"  - `{out.symbol}`（权重 {out.weight_pct:.2f}% | "
                f"TTM={_fmt(out.trailing_pe)}, Fwd={_fmt(out.forward_pe)}）："
                f"{out.reason_category} — {out.impact_note}"
            )

    extra_val: list[str] = [
        f"盈利收益率={_fmt(v.earnings_yield_pct, '%')}",
        f"名义 ERP (^TNX)={_fmt(v.erp_pct, '%')}",
    ]
    if v.dividend_yield_pct is not None:
        div_p = (
            f"（5Y分位 {_fmt_pct_int(v.dividend_yield_5y_percentile)}）"
            if v.dividend_yield_5y_percentile is not None
            else ""
        )
        extra_val.append(f"股息率={v.dividend_yield_pct}%{div_p}")
    if v.ev_to_ebitda is not None:
        extra_val.append(f"EV/EBITDA={v.ev_to_ebitda}")
    if v.price_to_fcf is not None:
        extra_val.append(f"P/FCF={v.price_to_fcf}")
    lines.append(f"- **风险溢价与交叉估值：** {' | '.join(extra_val)}")

    lines.append(
        f"- **技术与情绪共振：** 日/周 RSI(14)={_fmt(t.rsi_daily_14)}/{_fmt(t.rsi_weekly_14)} | "
        f"200-DMA 偏离={_fmt(t.dist_200dma_pct, '%')} (Z={_fmt(t.dist_200dma_zscore)}) | "
        f"布林带 %B={_fmt(t.bollinger_pct_b)} | 52W回撤={_fmt(t.drawdown_52w_pct, '%')} | "
        f"IV Rank={_fmt(t.iv_rank, '%')}"
    )
    challenge_txt = "是（触发防追高/情绪复核）" if d.triggers_pre_trade_challenge else "否"
    lines.append(
        f"- **P4 执行与 DCA 节奏：** `{d.dca_pacing.value}` | Pre-Trade Challenge: {challenge_txt}"
    )
    lines.append(
        f"- **数据源与置信度：** 来源={', '.join(d.data_sources) or 'N/A'} | "
        f"口径={v.methodology or 'N/A'} | 置信度=`{d.confidence.value}`"
    )
    if d.warnings:
        lines.append(f"- **数据降级提示：** {'; '.join(d.warnings)}")
    return lines


def format_diagnostics_markdown(report: DiagnosticsReport) -> str:
    """Render DiagnosticsReport in PRD v1.3 §9.5 4-block markdown format."""
    macro_parts = [
        f"10Y 美债={_fmt(report.treasury_10y_pct, '%')}",
        f"VIX={_fmt(report.vix)}",
        f"Put/Call={_fmt(report.put_call_ratio)}",
    ]
    lines: list[str] = [
        f"## 估值透视与市场状态诊断看板 ({report.as_of.date().isoformat()})",
        f"**宏观锚点：** {' | '.join(macro_parts)}",
        "",
        "### 1. 核心指标总览对比表",
        "| 标的 | 现价 | TTM P/E | Fwd P/E | 5Y/10Y分位 | 名义 ERP (^TNX) | "
        "日/周 RSI | 200DMA偏离(Z) | 52W回撤 | 二维状态 | DCA 节奏 |",
        "| :--- | ---: | ---: | ---: | :---: | ---: | :---: | :---: | ---: | :--- | :--- |",
    ]

    for d in report.diagnostics:
        v = d.valuation
        t = d.technicals
        p5 = _fmt_pct_int(v.pe_5y.percentile) if v.pe_5y else "N/A"
        p10 = _fmt_pct_int(v.pe_10y.percentile) if v.pe_10y else "N/A"
        rsi_dw = f"{_fmt(t.rsi_daily_14)}/{_fmt(t.rsi_weekly_14)}"
        dma_z = f"{_fmt(t.dist_200dma_pct, '%')} ({_fmt(t.dist_200dma_zscore)})"
        lines.append(
            f"| {d.symbol} | ${v.current_price} | {_fmt(v.trailing_pe)} | {_fmt(v.forward_pe)} | "
            f"{p5}/{p10} | {_fmt(v.erp_pct, '%')} | {rsi_dw} | {dma_z} | "
            f"{_fmt(t.drawdown_52w_pct, '%')} | {d.regime_label} | {d.dca_pacing.value} |"
        )

    lines.append("")
    lines.append("### 2. 逐标的深度拆解与数据口径")
    for d in report.diagnostics:
        lines.extend(_format_deep_dive(d))
        lines.append("")

    return "\n".join(lines).rstrip()
