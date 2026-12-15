"""Streamlit Interactive Dashboard for Personal Investment Agent (Phase 2).

Calls the stateless FastAPI REST API via HTTP and uses Streamlit's `@st.cache_data`
plus an explicit refresh button to keep interactive widgets responsive.
"""

from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd
import streamlit as st

from investment_agent.dashboard.charts import (
    build_dca_allocation_chart,
    build_macro_thermometer_chart,
    build_nlv_history_chart,
    build_sleeve_comparison_chart,
)
from investment_agent.dashboard.client import ApiClientError, InvestmentApiClient

st.set_page_config(
    page_title="Personal Investment Agent — 投资决策看板",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _fmt_usd(val: Any) -> str:
    if val is None:
        return "N/A"
    try:
        return f"${float(val):,.2f}"
    except (TypeError, ValueError):
        return str(val)


def _fmt_pct(val: Any, *, signed: bool = False) -> str:
    if val is None:
        return "N/A"
    try:
        num = float(val)
        return f"{num:+.2f}%" if signed else f"{num:.2f}%"
    except (TypeError, ValueError):
        return str(val)


@st.cache_data(ttl=300, show_spinner=False)
def _fetch_health(api_url: str) -> dict[str, Any]:
    return InvestmentApiClient(api_url).health()


@st.cache_data(ttl=300, show_spinner=False)
def _fetch_overview(api_url: str, source: str, offline: bool) -> dict[str, Any]:
    return InvestmentApiClient(api_url).portfolio_overview(source=source, offline=offline)


@st.cache_data(ttl=300, show_spinner=False)
def _fetch_macro_dca(
    api_url: str,
    source: str,
    offline: bool,
    amount_str: str | None,
    cape_str: str | None,
) -> dict[str, Any]:
    amount = Decimal(amount_str) if amount_str else None
    cape = Decimal(cape_str) if cape_str else None
    return InvestmentApiClient(api_url).macro_dca(
        source=source,
        offline=offline,
        amount=amount,
        cape=cape,
    )


@st.cache_data(ttl=300, show_spinner=False)
def _fetch_pdi(api_url: str, source: str, offline: bool) -> dict[str, Any]:
    return InvestmentApiClient(api_url).pdi_recommendations(source=source, offline=offline)


@st.cache_data(ttl=120, show_spinner=False)
def _fetch_decisions(api_url: str, decision_source: str, limit: int = 100) -> dict[str, Any]:
    return InvestmentApiClient(api_url).list_decisions(source=decision_source, limit=limit)


def _render_sidebar() -> tuple[str, str, bool]:
    st.sidebar.title("🧭 投资决策控制台")
    st.sidebar.caption("Phase 2 Interactive Dashboard · RECOMMEND_ONLY")

    default_url = os.environ.get("INVEST_AGENT_API_URL", "http://127.0.0.1:8000")
    api_url = st.sidebar.text_input("REST API 地址", value=default_url).strip().rstrip("/")

    source = st.sidebar.selectbox(
        "数据源模式",
        options=["auto", "supabase", "csv"],
        index=0,
        format_func=lambda x: {
            "auto": "自动 (Supabase 优先，回退示例 CSV)",
            "supabase": "Supabase 实时持久化库",
            "csv": "本地示例 CSV",
        }[x],
    )
    offline = st.sidebar.toggle(
        "离线模式 (跳过 yfinance / FRED 外部拉取)",
        value=False,
    )

    if st.sidebar.button("🔄 立即刷新行情与宏观", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

    if st.sidebar.button("📥 同步 Robinhood 实盘持仓", use_container_width=True):
        with st.sidebar, st.spinner("正在只读同步 Robinhood 持仓与现金..."):
            try:
                sync_res = InvestmentApiClient(api_url, timeout=60.0).sync_robinhood(
                    live_prices=not offline,
                    save_supabase=True,
                )
                st.session_state["last_rh_sync"] = sync_res
                st.cache_data.clear()
                st.rerun()
            except ApiClientError as exc:
                st.error(f"同步失败：{exc}")

    last_sync = st.session_state.get("last_rh_sync")
    if isinstance(last_sync, dict):
        st.sidebar.info(
            f"已同步 Robinhood（快照 #{last_sync.get('snapshot_id', 'N/A')}）\n\n"
            f"NLV: {_fmt_usd(last_sync.get('net_liquidation_value'))} · "
            f"现金: {_fmt_usd(last_sync.get('total_cash'))}"
        )

    st.sidebar.divider()
    try:
        health = _fetch_health(api_url)
        sb_state = "已配置" if health.get("supabase_configured") else "未配置 (CSV 回退)"
        st.sidebar.success(
            f"API 在线 · 模式: `{health.get('execution_mode', 'RECOMMEND_ONLY')}`\n\n"
            f"宪法版本: `{health.get('constitution_version', 'N/A')}`\n\n"
            f"Supabase: `{sb_state}`\n\n"
            f"活跃券商: `{', '.join(health.get('active_brokers') or [])}`"
        )
    except ApiClientError as exc:
        st.sidebar.error(f"后端连接异常：{exc}")

    return api_url, source, offline


def _render_portfolio_tab(api_url: str, source: str, offline: bool) -> None:
    with st.spinner("正在加载组合总览与 P0 数据质量报告..."):
        data = _fetch_overview(api_url, source, offline)

    snapshot = data["snapshot"]
    dq = snapshot["dq_report"]
    ips = data["ips_check"]
    analytics = data["analytics"]
    rebalance = data.get("rebalance")
    history = data.get("history") or []

    st.caption(
        f"数据源: `{data['data_source']}` | 快照时间: `{snapshot['as_of']}` | "
        f"活跃券商: `{', '.join(data.get('active_brokers') or [])}`"
    )

    # P0 Data Quality Gate & IPS Status Banners
    dq_status = dq["status"]
    col_dq, col_ips = st.columns(2)
    with col_dq:
        if dq_status == "passed":
            st.success("✅ P0 数据质量门禁：PASSED（允许生成正式建议）")
        elif dq_status == "warning":
            st.warning(f"⚠️ P0 数据质量门禁：WARNING（发现 {len(dq.get('issues') or [])} 条告警）")
        else:
            st.error("🛑 P0 数据质量门禁：BLOCKED（已拦截正式买卖建议）")
        if dq.get("issues"):
            with st.expander("查看数据质量明细"):
                for issue in dq["issues"]:
                    st.write(
                        f"- **[{issue['severity'].upper()}]** `{issue['check_name']}`: "
                        f"{issue['message']}"
                    )

    with col_ips:
        if ips["passed"]:
            st.success("✅ IPS 宪法约束：全部通过（单股/行业上限与现金底线合规）")
        else:
            st.error("🚨 IPS 宪法约束：存在硬性超限，请检查下方告警")
        if ips.get("warnings"):
            with st.expander(f"查看 IPS 提示 ({len(ips['warnings'])} 条)"):
                for warn in ips["warnings"]:
                    st.write(f"- {warn}")

    # Top KPI Metrics
    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("总净值 (NLV)", _fmt_usd(snapshot["net_liquidation_value"]))
    m2.metric("持仓市值", _fmt_usd(snapshot["invested_value"]))
    m3.metric("现金总额", _fmt_usd(snapshot["total_cash"]))
    m4.metric("年化收益 (XIRR)", _fmt_pct(analytics.get("xirr_pct"), signed=True))
    m5.metric(
        "当前回撤",
        _fmt_pct(analytics.get("drawdown_pct")),
        delta=f"峰值 {_fmt_usd(analytics.get('peak_nlv'))}",
        delta_color="off",
    )
    m6.metric(
        "时间加权收益 (TWR)",
        _fmt_pct(analytics.get("twr_pct"), signed=True),
        delta=f"CAGR {_fmt_pct(analytics.get('cagr_pct'), signed=True)}",
        delta_color="off",
    )

    st.divider()

    # Charts Row
    c_left, c_right = st.columns([3, 2])
    with c_left:
        if rebalance and rebalance.get("sleeves"):
            st.plotly_chart(build_sleeve_comparison_chart(rebalance), use_container_width=True)
        else:
            st.info("尚未在宪法配置中启用 `allocation_strategy`。")

    with c_right:
        if len(history) >= 2:
            st.plotly_chart(build_nlv_history_chart(history), use_container_width=True)
        else:
            st.subheader("历史净值曲线 (NLV)")
            st.info(
                "当前仅有 1 个快照点（本地 CSV 或首次同步）。"
                "当 Supabase 积累多个交易日快照后，此处会自动绘制历史净值与现金走势曲线。"
            )
            conc = ips.get("concentration") or {}
            st.metric("可投资现金 (扣除应急/税费)", _fmt_usd(conc.get("investable_cash_usd")))
            st.metric("可投资现金占比", _fmt_pct(conc.get("investable_cash_pct")))

    # Positions Table
    st.subheader("📋 聚合持仓明细")
    agg_positions = snapshot.get("aggregated_positions") or []
    if agg_positions:
        rows = [
            {
                "代码": p["symbol"],
                "资产类型": p["asset_type"],
                "持仓数量": float(p["total_quantity"]),
                "最新价 ($)": float(p["market_price"]) if p.get("market_price") else None,
                "市值 ($)": float(p["total_market_value"]),
                "成本 ($)": float(p["total_cost_basis"]) if p.get("total_cost_basis") else None,
                "未实现盈亏 ($)": (
                    float(p["unrealized_pl"]) if p.get("unrealized_pl") is not None else None
                ),
                "权重 (%)": float(p["weight_pct"]),
                "涉及券商": ", ".join(p.get("brokers") or []),
            }
            for p in agg_positions
        ]
        st.dataframe(
            pd.DataFrame(rows),
            use_container_width=True,
            hide_index=True,
            column_config={
                "最新价 ($)": st.column_config.NumberColumn(format="$%.2f"),
                "市值 ($)": st.column_config.NumberColumn(format="$%.2f"),
                "成本 ($)": st.column_config.NumberColumn(format="$%.2f"),
                "未实现盈亏 ($)": st.column_config.NumberColumn(format="$%.2f"),
                "权重 (%)": st.column_config.NumberColumn(format="%.2f%%"),
            },
        )
    else:
        st.info("当前快照中没有持仓记录。")


def _render_macro_dca_tab(api_url: str, source: str, offline: bool) -> None:
    st.subheader("🌡️ 宏观三因子 SGOV 护盾温度计 & 月度 DCA 路由")

    ctrl1, ctrl2, ctrl3 = st.columns([2, 2, 1])
    with ctrl1:
        dca_amount = st.number_input(
            "本月定投试算金额 (USD，0 表示使用宪法默认金额)",
            min_value=0.0,
            max_value=500000.0,
            value=0.0,
            step=500.0,
        )
    with ctrl2:
        cape_text = st.text_input(
            "可选 Shiller CAPE 覆盖值（留空则使用实时 ECY）",
            value="",
            placeholder="例如 34.5",
        ).strip()
    with ctrl3:
        st.write("")
        st.write("")
        st.caption("修改参数后自动调用 API 试算")

    amount_str = f"{dca_amount:.2f}" if dca_amount > 0 else None
    cape_str: str | None = None
    if cape_text:
        try:
            Decimal(cape_text)
            cape_str = cape_text
        except InvalidOperation:
            st.error("CAPE 覆盖值必须为合法数字。")
            return

    with st.spinner("正在计算宏观护盾温度计与月度 DCA 路由..."):
        data = _fetch_macro_dca(api_url, source, offline, amount_str, cape_str)

    shield = data["shield_plan"]
    dca = data["dca_plan"]
    rebalance = data["rebalance"]
    signals = shield.get("macro_signals") or {}

    # Shield Regime Banner
    regime = shield["regime"]
    headline = shield.get("headline") or regime
    if regime in {"DEPLOY_T1", "DEPLOY_T2"}:
        st.error(f"🔥 护盾触发危机部署 [{regime}]：{headline}")
    elif regime == "RECOVERY_HOLD":
        st.warning(f"⏸️ 护盾恢复观察期 [{regime}]：{headline}")
    elif regime == "REFILL_SHIELD":
        st.info(f"🛡️ 护盾待回补 [{regime}]：{headline}")
    else:
        st.success(f"🟢 护盾常态持有 [{regime}]：{headline}")

    # Macro Thermometer Gauges
    st.plotly_chart(build_macro_thermometer_chart(shield), use_container_width=True)

    # Secondary Macro & Shield KPIs
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("实际超额盈利收益率 ECY (DFII10)", _fmt_pct(signals.get("ecy_pct")))
    k2.metric("10Y TIPS 实际利率 (DFII10)", _fmt_pct(signals.get("real_10y_yield_pct")))
    k3.metric("收益率曲线 (T10Y2Y)", _fmt_pct(signals.get("t10y2y_spread_pct")))
    shield_actual = _fmt_pct(shield.get("shield_actual_pct"))
    shield_target = _fmt_pct(shield.get("shield_target_pct"))
    k4.metric("SGOV 实际 / 目标占比", f"{shield_actual} / {shield_target}")
    k5.metric(
        "建议危机部署金额",
        _fmt_usd(shield.get("recommended_deploy_usd")),
        delta=f"可部署上限 {_fmt_usd(shield.get('deployable_shield_usd'))}",
        delta_color="off",
    )

    if shield.get("triggered_conditions") or shield.get("suppressed_conditions"):
        with st.expander("查看宏观触发条件与门控详情"):
            for cond in shield.get("triggered_conditions") or []:
                st.write(f"- ✅ 已触发：{cond}")
            for cond in shield.get("suppressed_conditions") or []:
                st.write(f"- ⏸️ 已抑制：{cond}")
            for note in shield.get("notes") or []:
                st.write(f"- ℹ️ {note}")

    st.divider()

    # Monthly DCA Routing
    dca_preset = dca["active_preset"]
    dca_total_str = _fmt_usd(dca["total_amount_usd"])
    st.subheader(f"💰 月度 DCA 路由方案（预设: `{dca_preset}` · 总额: {dca_total_str}）")
    if dca.get("cash_floor_priority_triggered"):
        st.warning("⚠️ 现金/SGOV 底线优先触发：本轮资金将优先补足防御垫。")

    col_chart, col_tbl = st.columns([2, 3])
    with col_chart:
        st.plotly_chart(build_dca_allocation_chart(dca), use_container_width=True)

    with col_tbl:
        dca_rows = [
            {
                "代码": line["symbol"],
                "目标 (%)": float(line["target_pct"]),
                "实际 (%)": float(line["actual_pct"]),
                "低配缺口 (%)": float(line["deficit_pct"]),
                "估值乘数": float(line["regime_multiplier"]),
                "建议定投 ($)": float(line["allocated_usd"]),
                "说明": line.get("regime_note", ""),
            }
            for line in (dca.get("lines") or [])
        ]
        if dca_rows:
            st.dataframe(
                pd.DataFrame(dca_rows),
                use_container_width=True,
                hide_index=True,
                column_config={
                    "目标 (%)": st.column_config.NumberColumn(format="%.2f%%"),
                    "实际 (%)": st.column_config.NumberColumn(format="%.2f%%"),
                    "低配缺口 (%)": st.column_config.NumberColumn(format="%.2f%%"),
                    "估值乘数": st.column_config.NumberColumn(format="%.2fx"),
                    "建议定投 ($)": st.column_config.NumberColumn(format="$%.2f"),
                },
            )
        for note in dca.get("notes") or []:
            st.caption(f"• {note}")

    st.divider()

    # 5/25 Rebalance Check
    st.subheader("⚖️ 5/25 阈值再平衡偏离检查")
    if rebalance.get("needs_rebalance"):
        st.warning("⚠️ 检测到 Sleeve 权重触发 5/25 再平衡阈值，请关注以下偏离项。")
    else:
        st.success("✅ 所有战略 Sleeve 权重均在 5/25 容忍区间内，无需卖出调仓。")

    if rebalance.get("prohibited_holdings"):
        st.error(
            f"🚫 检测到宪法禁止持仓（合计 {_fmt_pct(rebalance.get('prohibited_total_pct'))}）："
            + ", ".join(
                f"{sym} ({_fmt_pct(pct)})"
                for sym, pct in rebalance["prohibited_holdings"].items()
            )
        )

    reb_rows = [
        {
            "Sleeve": s["sleeve"],
            "角色": s["role"],
            "目标 (%)": float(s["target_pct"]),
            "实际 (%)": float(s["actual_pct"]),
            "偏离 (%)": float(s["drift_pct"]),
            "容忍区间 (%)": f"[{s['lower_bound_pct']}%, {s['upper_bound_pct']}%]",
            "状态": s["status"],
        }
        for s in (rebalance.get("sleeves") or [])
    ]
    if reb_rows:
        st.dataframe(
            pd.DataFrame(reb_rows),
            use_container_width=True,
            hide_index=True,
            column_config={
                "目标 (%)": st.column_config.NumberColumn(format="%.2f%%"),
                "实际 (%)": st.column_config.NumberColumn(format="%.2f%%"),
                "偏离 (%)": st.column_config.NumberColumn(format="%+.2f%%"),
            },
        )


def _render_pdi_tab(api_url: str, source: str, offline: bool) -> None:
    st.subheader("🧠 PDI P0–P4 决策建议中心")

    with st.spinner("正在运行 P0–P4 确定性决策引擎..."):
        data = _fetch_pdi(api_url, source, offline)

    pdi = data["pdi_result"]
    recs = pdi.get("recommendations") or []

    if pdi.get("blocked_by_dq"):
        st.error("🛑 P0 数据质量门禁触发：已阻止正式买卖建议。")
        for reason in pdi.get("dq_block_reasons") or []:
            st.write(f"- {reason}")

    if pdi.get("ips_warnings"):
        with st.expander(f"⚠️ IPS 告警 ({len(pdi['ips_warnings'])} 条)"):
            for warn in pdi["ips_warnings"]:
                st.write(f"- {warn}")

    if recs:
        rec_rows = [
            {
                "代码": r["symbol"],
                "PDI 建议": r["action"],
                "裁决层级": r["resolution_priority"],
                "现价 ($)": float(r["current_price"]),
                "安全边际 (%)": (
                    float(r["margin_of_safety_pct"])
                    if r.get("margin_of_safety_pct") is not None
                    else None
                ),
                "基本面": r["fundamentals_status"],
                "仓位 (%)": float(r["portfolio_weight_pct"]),
                "置信度": r["confidence"],
                "需 5 问挑战": "是" if r.get("requires_pre_trade_challenge") else "否",
            }
            for r in recs
        ]
        st.dataframe(
            pd.DataFrame(rec_rows),
            use_container_width=True,
            hide_index=True,
            column_config={
                "现价 ($)": st.column_config.NumberColumn(format="$%.2f"),
                "安全边际 (%)": st.column_config.NumberColumn(format="%.1f%%"),
                "仓位 (%)": st.column_config.NumberColumn(format="%.2f%%"),
            },
        )

        with st.expander("🔍 查看各标的裁决依据与核心风险"):
            for r in recs:
                st.markdown(
                    f"**{r['symbol']}** — `{r['action']}` ({r['resolution_priority']} · "
                    f"置信度: `{r['confidence']}`)"
                )
                if r.get("conflict_resolution_note"):
                    st.caption(f"冲突裁决说明：{r['conflict_resolution_note']}")
                if r.get("evidence"):
                    st.write("证据：" + "；".join(r["evidence"]))
                if r.get("core_risks"):
                    st.write("核心风险：" + "；".join(r["core_risks"]))
                if r.get("re_eval_trigger"):
                    st.write(f"复评触发条件：{r['re_eval_trigger']}")
                st.divider()
    else:
        st.info("当前没有生成 PDI 建议记录。")

    st.divider()

    # Interactive Pre-Trade Challenge + Three-State Decision Journal
    col_challenge, col_journal = st.columns(2)
    rec_symbols = [r["symbol"] for r in recs] or ["VOO", "AAPL", "MSFT"]
    rec_action_map = {r["symbol"]: r["action"] for r in recs}

    with col_challenge:
        st.subheader("🛡️ 交易前 5 问挑战 (Pre-Trade Challenge)")
        c_sym = st.selectbox("选择标的", options=rec_symbols, key="challenge_symbol")
        custom_sym = st.text_input(
            "或手动输入其他代码（留空则使用上方选择）",
            value="",
            key="challenge_custom_sym",
        ).strip().upper()
        active_sym = custom_sym or c_sym
        default_action = rec_action_map.get(active_sym, "Accumulate")
        proposed_action = st.text_input(
            "拟执行动作",
            value=default_action,
            key="challenge_action",
        )

        if st.button("生成 5 问挑战清单", type="primary", use_container_width=True):
            try:
                challenge = InvestmentApiClient(api_url).pre_trade_challenge(
                    symbol=active_sym,
                    proposed_action=proposed_action,
                    source=source,
                    offline=offline,
                )
                st.session_state["active_challenge"] = challenge
            except ApiClientError as exc:
                st.error(str(exc))

        active_challenge = st.session_state.get("active_challenge")
        if active_challenge:
            ch_sym = active_challenge["symbol"]
            ch_act = active_challenge["proposed_action"]
            ch_wt = active_challenge["current_weight_pct"]
            st.info(
                f"**{ch_sym}** · 拟动作: `{ch_act}` · 当前仓位: `{ch_wt}%`\n\n"
                f"估值锚点: {active_challenge['valuation_summary']}"
            )
            for note in active_challenge.get("ips_alignment_notes") or []:
                st.caption(f"• {note}")
            st.markdown("**请在执行前逐项反思：**")
            for q in active_challenge.get("questions") or []:
                st.write(q)

    with col_journal:
        st.subheader("📝 三态决策日志记录 (Decision Journal)")
        default_j_sym = (
            st.session_state["active_challenge"]["symbol"]
            if st.session_state.get("active_challenge")
            else active_sym
        )
        j_symbol = (
            st.text_input("标的代码", value=default_j_sym, key="journal_symbol").strip().upper()
        )
        j_state = st.selectbox(
            "决策状态",
            options=[
                "executed_and_recorded",
                "deferred_with_reminder",
                "rejected_with_reason",
            ],
            format_func=lambda s: {
                "executed_and_recorded": "已执行并记录 (executed_and_recorded)",
                "deferred_with_reminder": "延后并设提醒 (deferred_with_reminder)",
                "rejected_with_reason": "拒绝并留原因 (rejected_with_reason)",
            }[s],
        )
        j_rec_action = st.text_input(
            "原推荐动作",
            value=rec_action_map.get(j_symbol, proposed_action),
            key="journal_rec_action",
        )

        exec_price: float | None = None
        exec_qty: float | None = None
        reminder_cond: str | None = None
        reject_reason: str | None = None

        if j_state == "executed_and_recorded":
            p_col, q_col = st.columns(2)
            with p_col:
                exec_price = st.number_input("成交均价 ($)", min_value=0.01, value=100.0, step=1.0)
            with q_col:
                exec_qty = st.number_input("成交数量 (股)", min_value=0.0001, value=1.0, step=1.0)
        elif j_state == "deferred_with_reminder":
            reminder_cond = st.text_input(
                "复评提醒条件（必填）",
                placeholder="例如：回撤至 Base 估值下方 10% 或下季财报后",
            )
        else:
            reject_reason = st.text_input(
                "拒绝原因（必填）",
                placeholder="例如：优先保留现金等待更佳安全边际",
            )

        challenge_notes = st.text_area(
            "Pre-Trade Challenge 反思笔记（可选）",
            placeholder="记录情绪检查、基本面变化与逆向预案...",
            height=90,
        )

        if st.button("提交决策日志", type="primary", use_container_width=True):
            payload: dict[str, Any] = {
                "symbol": j_symbol,
                "decision_state": j_state,
                "recommended_action": j_rec_action,
                "pre_trade_challenge_notes": challenge_notes,
            }
            if j_state == "executed_and_recorded":
                payload["executed_price"] = str(exec_price)
                payload["executed_quantity"] = str(exec_qty)
            elif j_state == "deferred_with_reminder":
                payload["reminder_condition"] = reminder_cond
            else:
                payload["rejection_reason"] = reject_reason

            try:
                res = InvestmentApiClient(api_url).create_decision(payload)
                targets = ", ".join(res.get("persisted_to") or [])
                st.success(f"✅ 已记录 `{j_symbol}` 决策（已持久化至: `{targets}`）")
                _fetch_decisions.clear()
            except ApiClientError as exc:
                st.error(str(exc))

    # Decision History Table
    st.divider()
    st.subheader("📚 历史决策日志")
    decision_source = "local" if source == "csv" else source
    try:
        hist = _fetch_decisions(api_url, decision_source, limit=50)
        entries = hist.get("entries") or []
        st.caption(f"日志来源: `{hist.get('source', 'local')}` | 共 {len(entries)} 条")
        if entries:
            hist_rows = [
                {
                    "时间": str(e.get("created_at", ""))[:19].replace("T", " "),
                    "代码": e["symbol"],
                    "状态": e["decision_state"],
                    "原建议": e.get("recommended_action", ""),
                    "成交价": e.get("executed_price"),
                    "数量": e.get("executed_quantity"),
                    "提醒条件": e.get("reminder_condition") or "",
                    "拒绝原因": e.get("rejection_reason") or "",
                    "挑战笔记": e.get("pre_trade_challenge_notes") or "",
                }
                for e in entries
            ]
            st.dataframe(pd.DataFrame(hist_rows), use_container_width=True, hide_index=True)
        else:
            st.info("暂无历史决策记录，可在上方提交第一条决策日志。")
    except ApiClientError as exc:
        st.warning(f"无法读取历史决策日志：{exc}")


def main() -> None:
    api_url, source, offline = _render_sidebar()

    st.title("📊 Personal Investment Agent — 交互式投资决策看板")
    tab1, tab2, tab3 = st.tabs(
        [
            "📈 组合总览与 P0 数据质量",
            "🌡️ 宏观温度计与月度 DCA 路由",
            "🧠 PDI 决策中心与 5 问挑战",
        ]
    )

    with tab1:
        try:
            _render_portfolio_tab(api_url, source, offline)
        except ApiClientError as exc:
            st.error(str(exc))

    with tab2:
        try:
            _render_macro_dca_tab(api_url, source, offline)
        except ApiClientError as exc:
            st.error(str(exc))

    with tab3:
        try:
            _render_pdi_tab(api_url, source, offline)
        except ApiClientError as exc:
            st.error(str(exc))


if __name__ == "__main__":
    main()
