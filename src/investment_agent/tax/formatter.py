"""Human-readable Chinese Markdown formatter for RobinhoodTaxReport."""

from __future__ import annotations

from decimal import Decimal

from investment_agent.tax.models import RobinhoodTaxReport


def _usd(val: Decimal | None) -> str:
    if val is None:
        return "N/A"
    sign = "-" if val < 0 else ""
    return f"{sign}${abs(val):,.2f}"


def _signed_usd(val: Decimal | None) -> str:
    if val is None:
        return "N/A"
    sign = "+" if val > 0 else ("-" if val < 0 else "")
    return f"{sign}${abs(val):,.2f}"


def format_tax_report_markdown(report: RobinhoodTaxReport) -> str:
    """Render a comprehensive Chinese Markdown tax report for CLI consumption."""
    lines: list[str] = [
        f"# Robinhood {report.tax_year} 年度卖出汇总与省税行动报告",
        "",
        (
            f"- 基准日：`{report.as_of_date.isoformat()}` | "
            f"距年底剩余：**{report.days_left_in_tax_year} 天**"
            f"（参考最后交易日：`{report.last_trading_day_hint.isoformat()}`）"
        ),
        (
            f"- 假设税率：短期 `{report.short_term_tax_rate_pct}%` / "
            f"长期 `{report.long_term_tax_rate_pct}%` | "
            f"上期结转亏损：{_usd(report.prior_year_loss_carryforward_usd)}"
        ),
        (
            f"- 纳入应税账户：{', '.join(report.taxable_account_names) or '无'}"
        ),
    ]
    if report.roth_ira_sell_count > 0:
        lines.append(
            f"- （参考，免税不计入）Roth IRA 卖出：{report.roth_ira_sell_count} 笔 / "
            f"{_usd(report.roth_ira_sell_proceeds_usd)}"
        )

    gross_str = _usd(report.ytd_gross_proceeds_usd)
    net_str = _usd(report.ytd_net_proceeds_usd)
    cost_str = _usd(report.ytd_matched_cost_basis_usd)
    net_gl = _signed_usd(report.net_realized_gain_loss_usd)
    raw_gl = _signed_usd(report.raw_net_realized_gain_loss_usd)
    opt_gl = _signed_usd(report.option_realized_gain_loss_usd)
    net_after_cf = _signed_usd(report.net_taxable_gain_after_carryforward_usd)
    ded_used = _usd(report.ordinary_income_deduction_used_usd)
    ded_rem = _usd(report.remaining_3k_deduction_headroom_usd)
    loss_pool = _usd(report.total_unrealized_losses_usd)
    proh_loss = _usd(report.prohibited_unrealized_losses_usd)
    ws_loss = _usd(report.wash_sale_disallowed_loss_usd)
    tax_owed_str = (
        f"待补齐(暂估 {_usd(report.estimated_tax_owed_usd)})"
        if report.has_incomplete_data
        else _usd(report.estimated_tax_owed_usd)
    )
    opt_cnt = report.option_closed_count + report.option_expired_count

    lines.extend(
        [
            "",
            "## 1. 年度核心概览（YTD）",
            "",
            "| 指标 | 数值 |",
            "| :--- | ---: |",
            f"| 应税卖出笔数（股票 / 期权） | {report.ytd_sell_count} / {opt_cnt} |",
            f"| 股票卖出总金额（毛额 / 净额） | {gross_str} / {net_str} |",
            f"| 已匹配成本（覆盖率） | {cost_str} ({report.basis_coverage_pct}%) |",
            (
                f"| 股票净盈亏 / 期权净盈亏 | "
                f"{_signed_usd(report.stock_net_realized_gain_loss_usd)} / {opt_gl} |"
            ),
            f"| 已实现短期盈亏（ST，洗售后） | {_signed_usd(report.realized_st_gain_loss_usd)} |",
            f"| 已实现长期盈亏（LT，洗售后） | {_signed_usd(report.realized_lt_gain_loss_usd)} |",
            f"| 已实现净盈亏（原始 / 洗售调整后） | {raw_gl} / {net_gl} |",
            f"| 扣除结转后应税净盈亏 | {net_after_cf} |",
            f"| 应税股息（YTD） | {_usd(report.ytd_taxable_dividends_usd)} |",
            f"| 疑似洗售（保守剔除抵扣） | {report.wash_sale_count} 笔（剔除 {ws_loss}） |",
            f"| 预计税负 | {tax_owed_str} |",
            f"| 已用 / 剩余普通收入抵扣额度 | {ded_used} / {ded_rem} |",
            f"| 预计结转下年亏损 | {_usd(report.projected_loss_carryforward_next_year_usd)} |",
            f"| 可收割浮亏池（其中禁止资产） | {loss_pool}（禁止资产 {proh_loss}） |",
            f"| 预计最大可省税额 | {_usd(report.max_potential_tax_saving_usd)} |",
        ]
    )

    if report.data_warnings:
        lines.extend(["", "## ⚠️ 数据完整性提醒", ""])
        for w in report.data_warnings:
            lines.append(f"- {w}")

    if report.paired_tax_plan is not None:
        plan = report.paired_tax_plan
        lines.extend(
            [
                "",
                "## 💡 一体化省税配对方案",
                "",
                f"- {plan.summary}",
                (
                    f"- 禁止资产浮亏 {_usd(plan.prohibited_loss_harvested_usd)} + "
                    f"卫星浮亏 {_usd(plan.satellite_loss_harvested_usd)} = "
                    f"**合计收割 {_usd(plan.total_loss_harvested_usd)}**"
                ),
                (
                    f"- 可免税清理盈利禁止资产：{_usd(plan.prohibited_gains_offset_usd)} | "
                    f"普通收入抵扣：{_usd(plan.ordinary_deduction_usd)} | "
                    f"结转下年：{_usd(plan.projected_carryforward_usd)} | "
                    f"**预计综合省税：{_usd(plan.net_estimated_tax_saving_usd)}**"
                ),
            ]
        )

    lines.extend(["", "## 2. 省税行动清单（按优先级排序）", ""])
    for idx, act in enumerate(report.actions, start=1):
        impact_txt = f" · 影响约 {_usd(act.impact_usd)}" if act.impact_usd is not None else ""
        lines.append(f"{idx}. **[{act.priority.value}] {act.title}**{impact_txt}")
        lines.append(f"   - {act.detail}")

    if report.symbol_summaries:
        lines.extend(
            [
                "",
                "## 3. 按标的汇总本年卖出 / 期权平仓",
                "",
                (
                    "| 代码 | 笔数 | 数量 | 净卖出/平仓额 | 匹配成本 | "
                    "短期盈亏 | 长期盈亏 | 总盈亏 | 洗售 |"
                ),
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for s in report.symbol_summaries[:25]:
            lines.append(
                f"| {s.symbol} | {s.sell_count} | {s.total_quantity_sold.normalize():f} | "
                f"{_usd(s.net_proceeds_usd)} | {_usd(s.matched_cost_basis_usd)} | "
                f"{_signed_usd(s.short_term_gain_loss_usd)} | "
                f"{_signed_usd(s.long_term_gain_loss_usd)} | "
                f"{_signed_usd(s.total_realized_gain_loss_usd)} | {s.wash_sale_count} |"
            )

    if report.harvest_candidates:
        lines.extend(
            [
                "",
                "## 4. 可收割浮亏标的（Robinhood 应税账户）",
                "",
                "| 优先级 | 账户 | 代码 | 数量 | 市值 | 浮亏($) | 浮亏(%) | 预计省税 | 备注 |",
                "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
            ]
        )
        for c in report.harvest_candidates[:20]:
            pct_str = (
                f"{c.unrealized_loss_pct:+.1f}%"
                if c.unrealized_loss_pct is not None
                else "N/A"
            )
            note = c.wash_sale_risk_reason or (
                f"避开30天回补（{c.safe_rebuy_after.isoformat()}后）"
            )
            lines.append(
                f"| {c.priority_label} | {c.account_name} | {c.symbol} | "
                f"{c.quantity.normalize():f} | {_usd(c.market_value_usd)} | "
                f"{_signed_usd(c.unrealized_loss_usd)} | {pct_str} | "
                f"{_usd(c.estimated_tax_saving_usd)} | {note} |"
            )

    if report.approaching_long_term_lots:
        lines.extend(
            [
                "",
                "## 5. 即将满 1 年转长期税率持仓",
                "",
                "| 账户 | 代码 | 买入日 | 转长期日 | 剩余天数 | 数量 | 浮盈 | 预计省税差 |",
                "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: |",
            ]
        )
        for lot in report.approaching_long_term_lots:
            lines.append(
                f"| {lot.account_name} | {lot.symbol} | {lot.acquired_date.isoformat()} | "
                f"{lot.becomes_long_term_on.isoformat()} | {lot.days_remaining} | "
                f"{lot.quantity.normalize():f} | {_signed_usd(lot.unrealized_gain_usd)} | "
                f"{_usd(lot.estimated_rate_savings_usd)} |"
            )

    if report.option_realized_records:
        lines.extend(
            [
                "",
                "## 6. 本年期权已实现明细（FIFO / 到期作废）",
                "",
                "| 合约 | 账户 | 方向 | 数量 | 开仓日 | 平仓/到期日 | 类型 | 盈亏 | 备注 |",
                "| :--- | :--- | :--- | ---: | :--- | :--- | :--- | ---: | :--- |",
            ]
        )
        for orec in report.option_realized_records:
            lines.append(
                f"| {orec.contract} | {orec.account_name} | {orec.position_side} | "
                f"{orec.quantity.normalize():f} | {orec.open_date.isoformat()} | "
                f"{orec.close_date.isoformat()} | {orec.close_reason} | "
                f"{_signed_usd(orec.realized_gain_loss_usd)} | {orec.note} |"
            )

    if report.fifo_position_drifts:
        lines.extend(
            [
                "",
                "## 7. FIFO 剩余股数 vs 持仓快照漂移核对",
                "",
                "| 账户 | 代码 | FIFO股数 | 快照股数 | 差异 | 提示 |",
                "| :--- | :--- | ---: | ---: | ---: | :--- |",
            ]
        )
        for dr in report.fifo_position_drifts:
            lines.append(
                f"| {dr.account_name} | {dr.symbol} | {dr.fifo_qty.normalize():f} | "
                f"{dr.snapshot_qty.normalize():f} | {dr.delta_qty.normalize():f} | {dr.note} |"
            )

    if report.realized_sales:
        lines.extend(
            [
                "",
                "## 8. 本年应税股票卖出明细（FIFO）",
                "",
                "| 日期 | 账户 | 代码 | 数量 | 净卖出额 | 匹配成本 | 盈亏 | 期限 | 状态 | 洗售 |",
                "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- | :--- | :--- |",
            ]
        )
        for r in report.realized_sales:
            ws = (
                "是(IRA)"
                if r.wash_sale_ira_permanent
                else ("疑似" if r.wash_sale_suspected else "否")
            )
            lines.append(
                f"| {r.tx_date.isoformat()} | {r.account_name} | {r.symbol or 'UNKNOWN'} | "
                f"{r.quantity.normalize():f} | {_usd(r.net_proceeds_usd)} | "
                f"{_usd(r.cost_basis_usd)} | {_signed_usd(r.realized_gain_loss_usd)} | "
                f"{r.holding_term.value} | {r.basis_status.value} | {ws} |"
            )

    lines.extend(
        [
            "",
            "> 免责声明：以上基于账户 FIFO 批次与设定边际税率估算，仅供参考，不构成税务意见；"
            "报税请以券商年度 Form 1099-B 及注册会计师（CPA）核算为准。",
        ]
    )
    return "\n".join(lines)


def format_tax_switch_markdown(result) -> str:
    """Render TaxSwitchAnalysis as concise Chinese Markdown."""
    verdict_badge = {
        "SWITCH_WORTHWHILE": "✅ 税后划算（可考虑置换）",
        "HOLD_TAX_DRAG_TOO_HIGH": "🛑 税后不划算，拦截换手（建议继续持有）",
        "TLH_BONUS_SWITCH": "💎 浮亏顺带节税（无税负门槛，注意洗售）",
    }.get(result.verdict, result.verdict)
    lines = [
        f"# 加州 Taxable 税后换股测算：{result.sell_symbol} → {result.buy_symbol}",
        "",
        f"- **裁决**：**{verdict_badge}**",
        f"- **说明**：{result.rationale}",
        "",
        "| 测算项 | 数值 |",
        "| :--- | ---: |",
        f"| 卖出数量 / 现价 / 成本 | {result.quantity_to_sell} / "
        f"{_usd(result.current_price)} / {_usd(result.cost_basis_per_share)} |",
        f"| 卖出总额 / 未实现盈亏 | {_usd(result.gross_proceeds_usd)} / "
        f"{_signed_usd(result.unrealized_gain_loss_usd)} |",
        f"| 适用期限 / 税率 | {result.holding_term.value} / {result.applicable_tax_rate_pct}% |",
        f"| 预计税单（负值为抵税额度） | {_signed_usd(result.estimated_tax_bill_usd)} |",
        f"| 税后可再投资本金 | {_usd(result.net_reinvestable_usd)} |",
        f"| 本金即时税损占比 | {result.tax_drag_pct}% |",
        f"| 评估周期 / 原标的基准年化 | {result.horizon_years} 年 / "
        f"{result.baseline_old_return_pct}% |",
        f"| {result.horizon_years}Y 本金回本年化门槛 | "
        f"+{result.capital_recovery_annual_hurdle_pct}%/年 |",
        f"| 精确税后打平超额门槛 | +{result.exact_after_tax_breakeven_alpha_pct}%/年 |",
        f"| 输入预期年化超额 | +{result.expected_annual_alpha_pct}%/年 |",
        f"| {result.horizon_years}Y 持有税后终值 | {_usd(result.hold_terminal_after_tax_usd)} |",
        f"| {result.horizon_years}Y 换股税后终值 | "
        f"{_usd(result.switch_terminal_after_tax_usd)} |",
        f"| 税后净优势 | {_signed_usd(result.net_advantage_usd)} |",
    ]
    if result.warnings:
        lines.append("")
        lines.append("### 税务提醒")
        for w in result.warnings:
            lines.append(f"- ⚠️ {w}")
    return "\n".join(lines)

