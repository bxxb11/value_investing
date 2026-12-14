"""Plotly interactive chart builders for the Phase 2 Investment Dashboard."""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go
from plotly.subplots import make_subplots


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def build_sleeve_comparison_chart(rebalance: dict[str, Any]) -> go.Figure:
    """Build grouped bar chart comparing actual vs. target weights for each strategic sleeve."""
    sleeves = rebalance.get("sleeves") or []
    names = [s["sleeve"] for s in sleeves]
    actuals = [_to_float(s.get("actual_pct")) for s in sleeves]
    targets = [_to_float(s.get("target_pct")) for s in sleeves]
    drifts = [_to_float(s.get("drift_pct")) for s in sleeves]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="实际占比 (%)",
            x=names,
            y=actuals,
            marker_color="#2563EB",
            text=[f"{v:.1f}%" for v in actuals],
            textposition="outside",
            hovertemplate="%{x}<br>实际占比: %{y:.2f}%<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="目标占比 (%)",
            x=names,
            y=targets,
            marker_color="#94A3B8",
            text=[f"{v:.1f}%" for v in targets],
            textposition="outside",
            customdata=drifts,
            hovertemplate="%{x}<br>目标占比: %{y:.2f}%<br>偏离: %{customdata:+.2f}%<extra></extra>",
        )
    )
    fig.update_layout(
        title="各 Sleeve 实际权重 vs 目标权重",
        barmode="group",
        yaxis_title="占组合净值比例 (%)",
        xaxis_title="Sleeve",
        height=380,
        margin={"l": 40, "r": 20, "t": 50, "b": 40},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "right", "x": 1},
    )
    return fig


def build_nlv_history_chart(history: list[dict[str, Any]]) -> go.Figure:
    """Build historical Net Liquidation Value, Invested Value, and Cash curve."""
    dates = [str(pt["as_of"])[:10] for pt in history]
    nlvs = [_to_float(pt.get("net_liquidation_value")) for pt in history]
    invested = [_to_float(pt.get("invested_value")) for pt in history]
    cash = [_to_float(pt.get("total_cash")) for pt in history]

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=nlvs,
            mode="lines+markers",
            name="总净值 (NLV)",
            line={"color": "#2563EB", "width": 3},
            fill="tozeroy",
            fillcolor="rgba(37, 99, 235, 0.10)",
            hovertemplate="%{x}<br>NLV: $%{y:,.2f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=invested,
            mode="lines",
            name="持仓市值",
            line={"color": "#10B981", "width": 2, "dash": "dot"},
            hovertemplate="%{x}<br>持仓市值: $%{y:,.2f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=cash,
            mode="lines",
            name="现金",
            line={"color": "#F59E0B", "width": 2, "dash": "dash"},
            hovertemplate="%{x}<br>现金: $%{y:,.2f}<extra></extra>",
        )
    )
    fig.update_layout(
        title="历史净值曲线 (NLV)",
        yaxis_title="金额 (USD)",
        xaxis_title="日期",
        height=340,
        margin={"l": 40, "r": 20, "t": 50, "b": 40},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "right", "x": 1},
    )
    return fig


def build_macro_thermometer_chart(shield_plan: dict[str, Any]) -> go.Figure:
    """Build 3-gauge Macro Tri-Factor Thermometer for BAA10Y, ^VIX, and VOO ATH drawdown."""
    signals = shield_plan.get("macro_signals") or {}
    baa10y = _to_float(signals.get("baa10y_spread_pct"), 0.0)
    vix = _to_float(signals.get("vix"), 0.0)
    dd_raw = _to_float(signals.get("benchmark_drawdown_pct"), 0.0)
    dd_abs = abs(dd_raw)
    bench = signals.get("benchmark_symbol") or "VOO"

    fig = make_subplots(
        rows=1,
        cols=3,
        specs=[[{"type": "indicator"}, {"type": "indicator"}, {"type": "indicator"}]],
    )

    fig.add_trace(
        go.Indicator(
            mode="gauge+number",
            value=baa10y,
            number={"suffix": "%", "valueformat": ".2f"},
            title={"text": "信用利差 BAA10Y"},
            gauge={
                "axis": {"range": [0, 5.0]},
                "bar": {"color": "#1E293B"},
                "steps": [
                    {"range": [0, 2.6], "color": "#DCFCE7"},
                    {"range": [2.6, 3.0], "color": "#FEF9C3"},
                    {"range": [3.0, 3.8], "color": "#FED7AA"},
                    {"range": [3.8, 5.0], "color": "#FECACA"},
                ],
                "threshold": {"line": {"color": "#DC2626", "width": 3}, "value": 3.0},
            },
        ),
        row=1,
        col=1,
    )

    fig.add_trace(
        go.Indicator(
            mode="gauge+number",
            value=vix,
            number={"valueformat": ".1f"},
            title={"text": "恐慌指数 ^VIX"},
            gauge={
                "axis": {"range": [0, 60]},
                "bar": {"color": "#1E293B"},
                "steps": [
                    {"range": [0, 20], "color": "#DCFCE7"},
                    {"range": [20, 30], "color": "#FEF9C3"},
                    {"range": [30, 40], "color": "#FED7AA"},
                    {"range": [40, 60], "color": "#FECACA"},
                ],
                "threshold": {"line": {"color": "#DC2626", "width": 3}, "value": 30},
            },
        ),
        row=1,
        col=2,
    )

    fig.add_trace(
        go.Indicator(
            mode="gauge+number",
            value=dd_abs,
            number={"prefix": "-", "suffix": "%", "valueformat": ".1f"},
            title={"text": f"{bench} 距 ATH 回撤"},
            gauge={
                "axis": {"range": [0, 35]},
                "bar": {"color": "#1E293B"},
                "steps": [
                    {"range": [0, 5], "color": "#DCFCE7"},
                    {"range": [5, 10], "color": "#FEF9C3"},
                    {"range": [10, 20], "color": "#FED7AA"},
                    {"range": [20, 35], "color": "#FECACA"},
                ],
                "threshold": {"line": {"color": "#DC2626", "width": 3}, "value": 10},
            },
        ),
        row=1,
        col=3,
    )

    fig.update_layout(
        height=280,
        margin={"l": 20, "r": 20, "t": 40, "b": 10},
    )
    return fig


def build_dca_allocation_chart(dca_plan: dict[str, Any]) -> go.Figure:
    """Build horizontal bar chart showing recommended USD allocation per ETF sleeve."""
    lines = dca_plan.get("lines") or []
    symbols = [line["symbol"] for line in lines]
    amounts = [_to_float(line.get("allocated_usd")) for line in lines]
    notes = [line.get("regime_note", "") for line in lines]

    fig = go.Figure(
        go.Bar(
            x=amounts,
            y=symbols,
            orientation="h",
            marker_color="#0EA5E9",
            text=[f"${amt:,.2f}" for amt in amounts],
            textposition="outside",
            customdata=notes,
            hovertemplate="%{y}<br>建议定投: $%{x:,.2f}<br>%{customdata}<extra></extra>",
        )
    )
    fig.update_layout(
        title="月度 DCA 建议分配金额 (USD)",
        xaxis_title="分配金额 (USD)",
        yaxis_title="ETF / Sleeve",
        height=max(260, 55 * max(len(symbols), 1) + 90),
        margin={"l": 40, "r": 60, "t": 50, "b": 40},
        yaxis={"autorange": "reversed"},
    )
    return fig
