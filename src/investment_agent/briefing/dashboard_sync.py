"""Google Sheets dashboard payload builder and private Apps Script Webhook client."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel, Field

from investment_agent.briefing.generator import (
    _account_tax_badge,
    _build_discipline_note,
    _calc_pnl,
    _compute_account_summaries,
    _compute_staleness_warning,
    _concise_rec_note,
    _select_core_symbols,
)
from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.models.domain import AccountType, PortfolioSnapshot
from investment_agent.pdi.models import PDIRunResult, SatelliteGateStatus
from investment_agent.portfolio.snapshot import is_401k_account, split_401k_from_snapshot
from investment_agent.quality.gate import find_stale_broker_snapshots
from investment_agent.strategy import (
    DCARoutingPlan,
    IndexValuationSnapshot,
    RebalanceReport,
    ShieldDeploymentPlan,
    ShieldRegime,
)

if TYPE_CHECKING:
    from investment_agent.knowledge.models import KnowledgeContext
    from investment_agent.tax.models import RobinhoodTaxReport


class DashboardWebhookConfig(BaseModel):
    """Configuration for pushing structured dashboard tables to Apps Script Webhook."""

    webhook_url: str | None = None
    webhook_secret: str | None = None
    timeout_seconds: float = 30.0

    @classmethod
    def from_env(cls) -> DashboardWebhookConfig:
        url = (os.environ.get("GSHEETS_WEBHOOK_URL") or "").strip() or None
        secret = (os.environ.get("GSHEETS_WEBHOOK_SECRET") or "").strip() or None
        return cls(webhook_url=url, webhook_secret=secret)

    @property
    def is_configured(self) -> bool:
        return bool(self.webhook_url and self.webhook_secret)


class DashboardPayload(BaseModel):
    """Structured JSON payload consumed by ``scripts/google_apps_script_dashboard.gs``.

    All percentages/ratios are stored as decimal fractions (e.g., ``0.35`` for ``35.0%``,
    ``-0.037`` for ``-3.7%``) so Google Sheets native percentage formatting and formulas
    work directly without dividing by 100.
    """

    schema_version: str = "1.0"
    generated_at: str
    as_of_date: str
    overview: list[list[Any]] = Field(default_factory=list)
    history_nlv_rows: list[list[Any]] = Field(default_factory=list)
    accounts: list[list[Any]] = Field(default_factory=list)
    holdings: list[list[Any]] = Field(default_factory=list)
    strategy_blocks: dict[str, list[list[Any]]] = Field(default_factory=dict)
    tax_blocks: dict[str, list[list[Any]]] = Field(default_factory=dict)


def _to_float(val: Decimal | float | int | None, *, ndigits: int = 4) -> float | str:
    if val is None:
        return ""
    return round(float(val), ndigits)


def _pct_to_ratio(val: Decimal | float | int | None, *, ndigits: int = 6) -> float | str:
    if val is None:
        return ""
    return round(float(val) / 100.0, ndigits)


def _resolve_status(
    *,
    snapshot: PortfolioSnapshot,
    pdi_result: PDIRunResult,
    effective_shield: ShieldDeploymentPlan | None,
    knowledge_context: KnowledgeContext | None,
    core_set: set[str],
    observation_mode: bool,
    stale_brokers: list[tuple[str, str, int]],
    constitution: InvestmentConstitution,
) -> tuple[str, str, str]:
    """Return ``(status_level, status_banner, status_detail)`` aligned with email tiers."""
    if pdi_result.blocked_by_dq:
        reasons = "；".join(pdi_result.dq_block_reasons[:3]) or "数据质量门禁未通过"
        return (
            "P0_BLOCKED",
            f"🛑 P0 数据质量门禁阻断（{snapshot.as_of.date().isoformat()}）",
            f"{reasons}。请先重新同步券商持仓或刷新行情。",
        )

    suppressed_syms = (
        {ov.symbol.upper() for ov in knowledge_context.active_overrides}
        if knowledge_context is not None
        else set()
    )
    woken_overrides = (
        list(knowledge_context.woken_overrides) if knowledge_context is not None else []
    )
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
    if shield_triggered and effective_shield is not None:
        tier_tag = effective_shield.regime.value.replace("DEPLOY_", "")
        return (
            "SHIELD_DEPLOY",
            f"🔥 护盾阶梯部署触发（{tier_tag}）— 建议人工复核",
            effective_shield.headline,
        )
    if observation_mode:
        stale_desc = "、".join(f"{b}({age}天)" for b, _, age in stale_brokers)
        return (
            "OBSERVATION",
            f"🔭 观察简报模式 — 快照超 30 天未校准（{stale_desc}）",
            "已自动暂停个股/仓位买卖信号，请先同步最新券商持仓或 Fidelity CSV。",
        )
    urgent = bool(
        circuit_breakers
        or kill_exits
        or trim_signals
        or core_green_buys
        or pdi_result.drawdown_review_triggered
        or woken_overrides
    )
    if urgent:
        reasons_short: list[str] = []
        if circuit_breakers:
            reasons_short.append(f"{'/'.join(r.symbol for r in circuit_breakers)} 熔断告警")
        if kill_exits:
            reasons_short.append(f"{'/'.join(r.symbol for r in kill_exits)} 证伪清仓")
        if trim_signals:
            reasons_short.append(f"{'/'.join(r.symbol for r in trim_signals)} 止盈减仓")
        if core_green_buys:
            reasons_short.append(f"{'/'.join(r.symbol for r in core_green_buys)} 绿灯买区")
        if woken_overrides:
            reasons_short.append(f"{'/'.join(w.symbol for w in woken_overrides)} 例外唤醒")
        if pdi_result.drawdown_review_triggered:
            reasons_short.append("回撤复盘触发")
        reason_str = " · ".join(reasons_short)
        return (
            "ATTENTION",
            f"⚡ 今日需关注：{reason_str}",
            "核心标的触发高优先级信号或例外唤醒，请结合 Holdings 与 Strategy_Signals 复核。",
        )

    dca_amt = constitution.get_parameter_decimal("dca_amount_usd")
    dca_freq = constitution.parameters["dca_frequency"].value
    return (
        "NORMAL",
        "✅ 今日无需操作 — 组合健康，维持定投纪律",
        f"No Action Required · 维持既定 DCA 计划 (${dca_amt}/{dca_freq})。",
    )


def _compute_total_pnl(snapshot: PortfolioSnapshot) -> tuple[Decimal | None, Decimal | None]:
    """Sum unrealized P&L and cost basis across all positions that report cost basis."""
    total_pnl = Decimal("0")
    total_cost = Decimal("0")
    has_any_pnl = False
    for pos in snapshot.positions:
        pnl_usd, _ = _calc_pnl(
            market_value=pos.market_value,
            quantity=pos.quantity,
            average_cost=pos.average_cost,
            explicit_pnl=pos.unrealized_pnl,
        )
        if pnl_usd is not None:
            total_pnl += pnl_usd
            has_any_pnl = True
        if (
            pos.quantity is not None
            and pos.average_cost is not None
            and pos.quantity > 0
            and pos.average_cost > 0
        ):
            total_cost += (pos.quantity * pos.average_cost).quantize(Decimal("0.01"))
    if not has_any_pnl:
        return None, None
    total_pnl = total_pnl.quantize(Decimal("0.01"))
    pnl_ratio: Decimal | None = None
    if total_cost > Decimal("0"):
        pnl_ratio = (total_pnl / total_cost).quantize(Decimal("0.000001"))
    return total_pnl, pnl_ratio


def _build_history_nlv_rows(
    *,
    snapshot: PortfolioSnapshot,
    tradable_snapshot: PortfolioSnapshot,
    history_rows: list[dict[str, Any]] | None,
    effective_shield: ShieldDeploymentPlan | None,
) -> list[list[Any]]:
    """Merge Supabase snapshot history (latest per day) + today's daily_mtm point."""
    by_date: dict[str, dict[str, Any]] = {}
    for row in history_rows or []:
        raw_as_of = row.get("as_of")
        if not raw_as_of:
            continue
        day_str = str(raw_as_of)[:10]
        if len(day_str) != 10:
            continue
        total_nlv = float(Decimal(str(row.get("net_liquidation_value", "0"))))
        invested = float(Decimal(str(row.get("invested_value", "0"))))
        cash = float(Decimal(str(row.get("total_cash", "0"))))
        by_date[day_str] = {
            "date": day_str,
            "total_nlv": round(total_nlv, 2),
            "tradable_nlv": "",
            "invested": round(invested, 2),
            "cash": round(cash, 2),
            "voo_dd_ratio": "",
            "hy_oas_ratio": "",
            "source": "supabase_snapshot",
        }

    today_str = snapshot.as_of.date().isoformat()
    voo_dd_ratio: float | str = ""
    hy_oas_ratio: float | str = ""
    if effective_shield is not None:
        voo_dd_ratio = _pct_to_ratio(effective_shield.benchmark.drawdown_ath_pct)
        hy_oas_ratio = _pct_to_ratio(effective_shield.benchmark.hy_oas_pct)

    by_date[today_str] = {
        "date": today_str,
        "total_nlv": round(float(snapshot.net_liquidation_value), 2),
        "tradable_nlv": round(float(tradable_snapshot.net_liquidation_value), 2),
        "invested": round(float(snapshot.invested_value), 2),
        "cash": round(float(snapshot.total_cash), 2),
        "voo_dd_ratio": voo_dd_ratio,
        "hy_oas_ratio": hy_oas_ratio,
        "source": "daily_mtm",
    }

    rows: list[list[Any]] = []
    peak = 0.0
    for day_str in sorted(by_date.keys()):
        item = by_date[day_str]
        nlv = float(item["total_nlv"])
        if nlv > peak:
            peak = nlv
        drawdown_ratio = round((nlv - peak) / peak, 6) if peak > 0 else 0.0
        rows.append(
            [
                item["date"],
                item["total_nlv"],
                item["tradable_nlv"],
                item["invested"],
                item["cash"],
                round(peak, 2),
                drawdown_ratio,
                item["voo_dd_ratio"],
                item["hy_oas_ratio"],
                item["source"],
            ]
        )
    return rows


def _build_accounts_table(snapshot: PortfolioSnapshot) -> list[list[Any]]:
    header = [
        "账户名称",
        "总净值",
        "全仓占比",
        "券商",
        "税务类型",
        "持仓市值",
        "现金",
        "持仓标的数",
        "参与策略决策",
    ]
    k401_ids = {a.account_id for a in snapshot.accounts if is_401k_account(a)}
    summaries = _compute_account_summaries(snapshot)
    rows: list[list[Any]] = [header]
    for item in summaries:
        acct_id = str(item["account_id"])
        acct_name = str(item["account_name"])
        acct_type = item["account_type"]
        assert isinstance(acct_type, AccountType)
        is_k401 = (
            acct_id in k401_ids or "401(k)" in acct_name.lower() or "401k" in acct_name.lower()
        )
        tax_label = "401(k)" if is_k401 else _account_tax_badge(acct_type)[0]
        rows.append(
            [
                acct_name,
                _to_float(Decimal(str(item["nlv"])), ndigits=2),
                _pct_to_ratio(Decimal(str(item["pct_of_total"]))),
                str(item["broker"]).capitalize(),
                tax_label,
                _to_float(Decimal(str(item["invested_value"])), ndigits=2),
                _to_float(Decimal(str(item["cash_value"])), ndigits=2),
                len(item["positions"]),  # type: ignore[arg-type]
                "仅概览(排除)" if is_k401 else "是",
            ]
        )
    return rows


def _classify_holding_role(
    symbol: str,
    *,
    is_k401: bool,
    core_etfs: set[str],
    shield_syms: set[str],
    prohibited_syms: set[str],
) -> str:
    if is_k401:
        return "401(k) 概览"
    sym = symbol.upper()
    if sym in prohibited_syms:
        return "禁止资产"
    if sym in shield_syms:
        return "SGOV 护盾"
    if sym in core_etfs:
        return "Core ETF"
    return "卫星个股"


def _build_holdings_table(
    *,
    snapshot: PortfolioSnapshot,
    pdi_result: PDIRunResult,
    constitution: InvestmentConstitution,
    observation_mode: bool,
) -> list[list[Any]]:
    header = [
        "代码",
        "资产角色",
        "账户",
        "券商",
        "税务类型",
        "数量",
        "均价",
        "现价",
        "市值",
        "未实现盈亏($)",
        "盈亏(%)",
        "全仓占比",
        "账户占比",
        "信号/门禁",
        "买区价",
        "置信度",
        "禁止资产",
        "状态/备注",
        "估值区间带",
        "建仓/止盈建议",
        "行业趋势(参考)",
    ]
    acct_meta = {acct.account_id: acct for acct in snapshot.accounts}
    k401_ids = {acct.account_id for acct in snapshot.accounts if is_401k_account(acct)}
    rec_by_sym = {rec.symbol.upper(): rec for rec in pdi_result.recommendations}

    core_etfs: set[str] = set()
    shield_syms: set[str] = {"SGOV", "SPAXX", "CASH"}
    prohibited_syms: set[str] = set()
    if constitution.allocation_strategy is not None:
        prohibited_syms = {s.upper() for s in constitution.allocation_strategy.prohibited_symbols}
        resolved = constitution.allocation_strategy.resolved_sleeves()
        for key, sleeve in resolved.items():
            key_u = key.upper()
            proxies = {p.upper() for p in sleeve.proxy_symbols}
            if sleeve.role == "core_etf":
                core_etfs.add(key_u)
                core_etfs.update(proxies)
            elif sleeve.role == "shield":
                shield_syms.add(key_u)
                shield_syms.update(proxies)

    summaries = _compute_account_summaries(snapshot)
    acct_nlv_by_id = {str(s["account_id"]): Decimal(str(s["nlv"])) for s in summaries}
    acct_name_by_id = {str(s["account_id"]): str(s["account_name"]) for s in summaries}
    total_nlv = snapshot.net_liquidation_value

    sorted_positions = sorted(snapshot.positions, key=lambda p: p.market_value, reverse=True)
    rows: list[list[Any]] = [header]
    for pos in sorted_positions:
        sym = pos.symbol.upper()
        acct = acct_meta.get(pos.account_id)
        acct_name = acct_name_by_id.get(pos.account_id, pos.account_id)
        is_k401 = (
            pos.account_id in k401_ids
            or "401(k)" in acct_name.lower()
            or "401k" in acct_name.lower()
        )
        acct_type = acct.account_type if acct is not None else pos.account_type
        tax_label = "401(k)" if is_k401 else _account_tax_badge(acct_type)[0]
        role = _classify_holding_role(
            sym,
            is_k401=is_k401,
            core_etfs=core_etfs,
            shield_syms=shield_syms,
            prohibited_syms=prohibited_syms,
        )
        is_prohibited = (not is_k401) and (sym in prohibited_syms)

        pnl_usd, pnl_pct = _calc_pnl(
            market_value=pos.market_value,
            quantity=pos.quantity,
            average_cost=pos.average_cost,
            explicit_pnl=pos.unrealized_pnl,
        )
        total_wt_ratio = (
            round(float(pos.market_value / total_nlv), 6) if total_nlv > Decimal("0") else 0.0
        )
        acct_nlv = acct_nlv_by_id.get(pos.account_id, Decimal("0"))
        acct_wt_ratio = (
            round(float(pos.market_value / acct_nlv), 6) if acct_nlv > Decimal("0") else 0.0
        )

        rec = None if is_k401 else rec_by_sym.get(sym)
        if is_k401:
            signal = "401(k) 仅概览"
            buy_zone: float | str = ""
            confidence = ""
            note = "雇主 401(k) 不参与个股/ETF 策略与风控计算"
        elif observation_mode:
            signal = "观察暂停"
            buy_zone = _to_float(rec.buy_zone_price, ndigits=2) if rec is not None else ""
            confidence = rec.percentile_confidence if rec is not None else ""
            note = "持仓快照超 30 天未校准，暂停买卖建议"
        elif rec is not None:
            signal = rec.display_signal
            buy_zone = _to_float(rec.buy_zone_price, ndigits=2)
            confidence = rec.percentile_confidence
            note = _concise_rec_note(rec)
        else:
            signal = "Hold"
            buy_zone = ""
            confidence = ""
            note = "常规持仓"

        rows.append(
            [
                sym,
                role,
                acct_name,
                pos.broker.value.capitalize(),
                tax_label,
                _to_float(pos.quantity, ndigits=6),
                _to_float(pos.average_cost, ndigits=4),
                _to_float(rec.current_price if rec is not None else pos.market_price, ndigits=4),
                _to_float(pos.market_value, ndigits=2),
                _to_float(pnl_usd, ndigits=2),
                _pct_to_ratio(pnl_pct),
                total_wt_ratio,
                acct_wt_ratio,
                signal,
                buy_zone,
                confidence,
                "是" if is_prohibited else "否",
                note,
                rec.compact_valuation_band if rec is not None else "",
                rec.sizing_hint if rec is not None else "",
                rec.industry_trend_regime if rec is not None else "",
            ]
        )
    return rows


def _build_strategy_blocks(
    *,
    pdi_result: PDIRunResult,
    constitution: InvestmentConstitution,
    dca_plan: DCARoutingPlan | None,
    rebalance_report: RebalanceReport | None,
    effective_shield: ShieldDeploymentPlan | None,
    knowledge_context: KnowledgeContext | None,
    index_valuations: list[IndexValuationSnapshot] | None,
) -> dict[str, list[list[Any]]]:
    # 1. Bucket summary (exactly 4 data rows for chart Strategy_Signals!A1:C5)
    bucket_rows: list[list[Any]] = [["大类资产", "实际占比", "目标占比", "偏离"]]
    core_actual = Decimal("0")
    core_target = Decimal("0")
    shield_actual = Decimal("0")
    shield_target = Decimal("0")
    sat_actual = Decimal("0")
    sat_target = Decimal("0")
    proh_actual = Decimal("0")
    if rebalance_report is not None:
        for s in rebalance_report.sleeves:
            if s.role == "core_etf":
                core_actual += s.actual_pct
                core_target += s.target_pct
            elif s.role == "shield":
                shield_actual += s.actual_pct
                shield_target += s.target_pct
            elif s.role == "satellite":
                sat_actual += s.actual_pct
                sat_target += s.target_pct
        proh_actual = rebalance_report.prohibited_total_pct

    for label, actual_p, target_p in [
        ("Core ETF 核心", core_actual, core_target),
        ("SGOV / 现金护盾", shield_actual, shield_target),
        ("卫星个股", sat_actual, sat_target),
        ("禁止资产", proh_actual, Decimal("0")),
    ]:
        bucket_rows.append(
            [
                label,
                _pct_to_ratio(actual_p),
                _pct_to_ratio(target_p),
                _pct_to_ratio(actual_p - target_p),
            ]
        )

    # 2. Sleeve / Core ETF DCA table (contiguous cols A-C for chart)
    dca_by_sym = (
        {ln.symbol.upper(): ln.allocated_usd for ln in dca_plan.lines}
        if dca_plan is not None
        else {}
    )
    deploy_by_sym = (
        {ln.symbol.upper(): ln.allocated_usd for ln in effective_shield.deployment_lines}
        if effective_shield is not None
        else {}
    )
    sleeve_rows: list[list[Any]] = [
        [
            "标的/Sleeve",
            "实际占比",
            "目标占比",
            "偏离",
            "角色",
            "5/25 状态",
            "本月 DCA 分配($)",
            "护盾部署($)",
        ]
    ]
    if rebalance_report is not None:
        for s in rebalance_report.sleeves:
            key_u = s.sleeve.upper()
            sleeve_rows.append(
                [
                    s.sleeve,
                    _pct_to_ratio(s.actual_pct),
                    _pct_to_ratio(s.target_pct),
                    _pct_to_ratio(s.drift_pct),
                    s.role,
                    s.status.value,
                    _to_float(dca_by_sym.get(key_u, Decimal("0")), ndigits=2),
                    _to_float(deploy_by_sym.get(key_u, Decimal("0")), ndigits=2),
                ]
            )

    # 3. Broad index/ETF valuations (display-only: Danjuan PE + SCHD/VXUS dividend yield)
    val_rows: list[list[Any]] = [
        [
            "指数",
            "对应 ETF",
            "TTM P/E",
            "P/E 历史分位",
            "温度区间",
            "PB",
            "PB 分位",
            "更新日期",
            "估值锚",
            "参考区间(Display-Only)",
        ]
    ]
    for item in index_valuations or []:
        eff_pct = item.effective_percentile_pct
        anchor_val = (
            _to_float(item.dividend_yield_ttm_pct, ndigits=2)
            if item.valuation_method == "dividend_yield_percentile"
            else _to_float(item.pe_ttm, ndigits=2)
        )
        method_label = (
            f"股息率 {anchor_val}%"
            if item.valuation_method == "dividend_yield_percentile" and anchor_val != ""
            else (
                "股息率分位"
                if item.valuation_method == "dividend_yield_percentile"
                else "PE分位"
            )
        )
        val_rows.append(
            [
                item.name,
                item.etf_symbol,
                _to_float(item.pe_ttm, ndigits=2),
                _pct_to_ratio(eff_pct),
                item.temperature_zone,
                _to_float(item.pb, ndigits=2),
                _pct_to_ratio(item.pb_percentile_pct),
                item.as_of_date or "",
                method_label,
                item.compact_price_band,
            ]
        )

    # 4. SGOV ATH Drawdown Shield ladder
    strat = constitution.allocation_strategy
    shield_cfg = strat.shield_deployment if strat is not None else None
    regime = effective_shield.regime if effective_shield is not None else ShieldRegime.NORMAL_HOLD
    t1_dd = shield_cfg.t1_drawdown_pct if shield_cfg is not None else Decimal("-15")
    t2_dd = shield_cfg.t2_drawdown_pct if shield_cfg is not None else Decimal("-20")
    t3_dd = shield_cfg.t3_drawdown_pct if shield_cfg is not None else Decimal("-25")
    t1_tgt = shield_cfg.t1_target_shield_pct if shield_cfg is not None else Decimal("3.5")
    t2_tgt = shield_cfg.t2_target_shield_pct if shield_cfg is not None else Decimal("2.0")
    t3_tgt = shield_cfg.t3_target_shield_pct if shield_cfg is not None else Decimal("0.5")
    shield_target_base = (
        effective_shield.shield_target_pct if effective_shield is not None else Decimal("5.0")
    )

    ladder_rows: list[list[Any]] = [
        ["档位", "触发条件(VOO距ATH)", "目标SGOV水位", "当前状态"],
        [
            "NORMAL",
            f"回撤 > {t1_dd}%",
            _pct_to_ratio(shield_target_base),
            "当前档位" if regime in {
                ShieldRegime.NORMAL_HOLD,
                ShieldRegime.REFILL_SHIELD,
                ShieldRegime.RECOVERY_HOLD,
            } else "待机",
        ],
        [
            "DEPLOY_T1",
            f"回撤 ≤ {t1_dd}%",
            _pct_to_ratio(t1_tgt),
            "已触发" if regime == ShieldRegime.DEPLOY_T1 else "未触发",
        ],
        [
            "DEPLOY_T2",
            f"回撤 ≤ {t2_dd}%",
            _pct_to_ratio(t2_tgt),
            "已触发" if regime == ShieldRegime.DEPLOY_T2 else "未触发",
        ],
        [
            "DEPLOY_T3",
            f"回撤 ≤ {t3_dd}%",
            _pct_to_ratio(t3_tgt),
            "已触发" if regime == ShieldRegime.DEPLOY_T3 else "未触发",
        ],
    ]

    # 5. Alerts, review triggers, overrides, IPS warnings, DQ blocks
    alert_rows: list[list[Any]] = [["类型", "标的", "级别/代码", "详情"]]
    for reason in pdi_result.dq_block_reasons:
        alert_rows.append(["P0阻断", "-", "DQ_BLOCKED", reason])
    for alert in pdi_result.p1_alerts:
        alert_rows.append(["P1风控", alert.symbol, alert.alert_type, alert.message])
    if effective_shield is not None and effective_shield.credit_risk_warning:
        alert_rows.append(
            ["信用告警", "HY_OAS", "CREDIT_BRAKE", effective_shield.credit_risk_message]
        )
    if knowledge_context is not None:
        for trig in knowledge_context.review_triggers:
            alert_rows.append(
                ["复盘触发", getattr(trig, "symbol", "-"), trig.severity, trig.message]
            )
        for ov in knowledge_context.active_overrides:
            alert_rows.append(
                [
                    "静默例外",
                    ov.symbol,
                    ov.override_id,
                    f"剩余 {ov.days_remaining} 天 (至 {ov.expires_at.isoformat()}): {ov.reason}",
                ]
            )
    for warn in pdi_result.ips_warnings:
        alert_rows.append(["IPS提示", "-", "WARNING", warn])
    if len(alert_rows) == 1:
        alert_rows.append(["正常", "-", "NONE", "当前无 P0/P1 告警或待处理复盘触发"])

    # 6. Satellite + Watchlist lifecycle table (PRD v1.8)
    sat_rows: list[list[Any]] = [
        [
            "代码",
            "状态",
            "门禁信号",
            "现价",
            "深买线(P30)",
            "合理上限(P45)",
            "公允中枢(P50)",
            "泡沫线(P85)",
            "5Y隐含IRR",
            "行业趋势(参考)",
            "操作建议",
        ]
    ]
    for rec in pdi_result.recommendations:
        if rec.satellite_gate is None:
            continue
        sat_rows.append(
            [
                rec.symbol,
                "观察池" if rec.is_watchlist else "持仓",
                rec.display_signal,
                _to_float(rec.current_price, ndigits=2),
                _to_float(rec.buy_zone_price, ndigits=2),
                _to_float(rec.starter_buy_price, ndigits=2),
                _to_float(rec.fair_value_mid_price, ndigits=2),
                _to_float(rec.trim_zone_price, ndigits=2),
                _pct_to_ratio(rec.estimated_5y_irr_pct),
                rec.industry_trend_regime,
                rec.sizing_hint or rec.conflict_resolution_note,
            ]
        )

    return {
        "bucket_summary": bucket_rows,
        "sleeve_dca": sleeve_rows,
        "index_valuations": val_rows,
        "shield_ladder": ladder_rows,
        "alerts_and_triggers": alert_rows,
        "satellite_watchlist": sat_rows,
    }


def _build_tax_blocks(tax_report: RobinhoodTaxReport | None) -> dict[str, list[list[Any]]]:
    actions_rows: list[list[Any]] = [["优先级", "代码", "行动建议", "预计影响($)", "执行详情"]]
    harvest_rows: list[list[Any]] = [
        [
            "优先级",
            "账户",
            "代码",
            "禁止资产",
            "数量",
            "现价",
            "市值($)",
            "浮亏($)",
            "浮亏(%)",
            "期限",
            "预计省税($)",
            "洗售风险",
            "Fidelity持仓",
            "安全回补日",
            "替代/备注",
        ]
    ]
    lt_rows: list[list[Any]] = [
        [
            "账户",
            "代码",
            "买入日",
            "满1年转长期日",
            "剩余天数",
            "数量",
            "成本($)",
            "现值($)",
            "浮盈($)",
            "预计省税差($)",
        ]
    ]
    sell_rows: list[list[Any]] = [
        [
            "卖出日期",
            "账户",
            "代码",
            "数量",
            "卖出均价",
            "毛额($)",
            "费用($)",
            "净卖出额($)",
            "匹配成本($)",
            "已实现盈亏($)",
            "短期盈亏($)",
            "长期盈亏($)",
            "持有期限",
            "成本状态",
            "洗售",
            "洗售备注",
        ]
    ]
    symbol_rows: list[list[Any]] = [
        [
            "代码",
            "卖出笔数",
            "卖出股数",
            "净卖出额($)",
            "匹配成本($)",
            "短期盈亏($)",
            "长期盈亏($)",
            "已实现盈亏($)",
            "未匹配额($)",
            "洗售笔数",
        ]
    ]
    option_rows: list[list[Any]] = [
        [
            "合约",
            "标的",
            "方向",
            "开仓日",
            "平仓/到期日",
            "原因",
            "张数",
            "开仓权利金($)",
            "平仓权利金($)",
            "已实现盈亏($)",
            "备注",
        ]
    ]
    drift_rows: list[list[Any]] = [
        ["账户", "代码", "FIFO剩余股数", "快照股数", "差异股数", "说明"]
    ]
    if tax_report is not None:
        for act in tax_report.actions:
            actions_rows.append(
                [
                    act.priority.value,
                    act.code,
                    act.title,
                    _to_float(act.impact_usd, ndigits=2),
                    act.detail,
                ]
            )
        for cand in tax_report.harvest_candidates:
            note_parts = [cand.wash_sale_risk_reason or cand.suggested_replacement]
            if cand.cross_rh_held_accounts:
                note_parts.append(f"RH他户重叠:{','.join(cand.cross_rh_held_accounts)}")
            note_text = " | ".join(p for p in note_parts if p)
            harvest_rows.append(
                [
                    cand.priority_label,
                    cand.account_name,
                    cand.symbol,
                    "是" if cand.is_prohibited else "否",
                    _to_float(cand.quantity, ndigits=6),
                    _to_float(cand.market_price, ndigits=4),
                    _to_float(cand.market_value_usd, ndigits=2),
                    _to_float(cand.unrealized_loss_usd, ndigits=2),
                    _pct_to_ratio(cand.unrealized_loss_pct),
                    cand.estimated_holding_term.value,
                    _to_float(cand.estimated_tax_saving_usd, ndigits=2),
                    "是" if cand.wash_sale_risk else "否",
                    "是" if cand.cross_broker_held_in_fidelity else "否",
                    cand.safe_rebuy_after.isoformat(),
                    note_text,
                ]
            )
        for lot in tax_report.approaching_long_term_lots:
            lt_rows.append(
                [
                    lot.account_name,
                    lot.symbol,
                    lot.acquired_date.isoformat(),
                    lot.becomes_long_term_on.isoformat(),
                    lot.days_remaining,
                    _to_float(lot.quantity, ndigits=6),
                    _to_float(lot.cost_basis_usd, ndigits=2),
                    _to_float(lot.current_value_usd, ndigits=2),
                    _to_float(lot.unrealized_gain_usd, ndigits=2),
                    _to_float(lot.estimated_rate_savings_usd, ndigits=2),
                ]
            )
        for sym_sum in tax_report.symbol_summaries:
            symbol_rows.append(
                [
                    sym_sum.symbol,
                    sym_sum.sell_count,
                    _to_float(sym_sum.total_quantity_sold, ndigits=6),
                    _to_float(sym_sum.net_proceeds_usd, ndigits=2),
                    _to_float(sym_sum.matched_cost_basis_usd, ndigits=2),
                    _to_float(sym_sum.short_term_gain_loss_usd, ndigits=2),
                    _to_float(sym_sum.long_term_gain_loss_usd, ndigits=2),
                    _to_float(sym_sum.total_realized_gain_loss_usd, ndigits=2),
                    _to_float(sym_sum.unmatched_proceeds_usd, ndigits=2),
                    sym_sum.wash_sale_count,
                ]
            )
        for sale in tax_report.realized_sales:
            ws_label = (
                "是(IRA永久)"
                if sale.wash_sale_ira_permanent
                else ("疑似" if sale.wash_sale_suspected else "否")
            )
            sell_rows.append(
                [
                    sale.tx_date.isoformat(),
                    sale.account_name,
                    sale.symbol or "UNKNOWN",
                    _to_float(sale.quantity, ndigits=6),
                    _to_float(sale.sell_price, ndigits=4),
                    _to_float(sale.gross_proceeds_usd, ndigits=2),
                    _to_float(sale.fees_usd, ndigits=2),
                    _to_float(sale.net_proceeds_usd, ndigits=2),
                    _to_float(sale.cost_basis_usd, ndigits=2),
                    _to_float(sale.realized_gain_loss_usd, ndigits=2),
                    _to_float(sale.short_term_gain_loss_usd, ndigits=2),
                    _to_float(sale.long_term_gain_loss_usd, ndigits=2),
                    sale.holding_term.value,
                    sale.basis_status.value,
                    ws_label,
                    sale.wash_sale_note,
                ]
            )
        for opt in tax_report.option_realized_records:
            option_rows.append(
                [
                    opt.contract,
                    opt.underlying,
                    opt.position_side,
                    opt.open_date.isoformat(),
                    opt.close_date.isoformat(),
                    "到期归零" if opt.close_reason == "expired" else "平仓",
                    _to_float(opt.quantity, ndigits=4),
                    _to_float(opt.open_premium_usd, ndigits=2),
                    _to_float(opt.close_premium_usd, ndigits=2),
                    _to_float(opt.realized_gain_loss_usd, ndigits=2),
                    opt.note,
                ]
            )
        for drift in tax_report.fifo_position_drifts:
            drift_rows.append(
                [
                    drift.account_name,
                    drift.symbol,
                    _to_float(drift.fifo_qty, ndigits=6),
                    _to_float(drift.snapshot_qty, ndigits=6),
                    _to_float(drift.delta_qty, ndigits=6),
                    drift.note,
                ]
            )
    return {
        "actions": actions_rows,
        "harvest_candidates": harvest_rows,
        "approaching_lt": lt_rows,
        "symbol_summaries": symbol_rows,
        "ytd_sells": sell_rows,
        "options": option_rows,
        "fifo_drifts": drift_rows,
    }


def build_dashboard_payload(
    snapshot: PortfolioSnapshot,
    pdi_result: PDIRunResult,
    constitution: InvestmentConstitution,
    *,
    dca_plan: DCARoutingPlan | None = None,
    rebalance_report: RebalanceReport | None = None,
    shield_plan: ShieldDeploymentPlan | None = None,
    previous_nlv: Decimal | None = None,
    previous_as_of: datetime | None = None,
    history_rows: list[dict[str, Any]] | None = None,
    knowledge_context: KnowledgeContext | None = None,
    decision_snapshot: PortfolioSnapshot | None = None,
    index_valuations: list[IndexValuationSnapshot] | None = None,
    tax_report: RobinhoodTaxReport | None = None,
    generated_at: datetime | None = None,
) -> DashboardPayload:
    """Build deterministic Google Sheets dashboard payload from evaluated portfolio outputs."""
    auto_decision_snap, k401_nlv = split_401k_from_snapshot(snapshot)
    tradable_snapshot = decision_snapshot if decision_snapshot is not None else auto_decision_snap
    effective_shield = (
        shield_plan
        if shield_plan is not None
        else (dca_plan.shield_plan if dca_plan is not None else None)
    )
    core_symbols, _ = _select_core_symbols(tradable_snapshot, constitution)
    core_set = set(core_symbols)

    stale_brokers = find_stale_broker_snapshots(
        snapshot.broker_basis_dates,
        reference_date=snapshot.as_of.date(),
        max_age_days=30,
    )
    observation_mode = bool(stale_brokers)
    status_level, status_banner, status_detail = _resolve_status(
        snapshot=snapshot,
        pdi_result=pdi_result,
        effective_shield=effective_shield,
        knowledge_context=knowledge_context,
        core_set=core_set,
        observation_mode=observation_mode,
        stale_brokers=stale_brokers,
        constitution=constitution,
    )

    total_pnl_usd, total_pnl_ratio = _compute_total_pnl(snapshot)
    delta_usd: float | str = ""
    delta_ratio: float | str = ""
    if previous_nlv is not None and previous_nlv > Decimal("0"):
        diff = (snapshot.net_liquidation_value - previous_nlv).quantize(Decimal("0.01"))
        delta_usd = float(diff)
        delta_ratio = round(float(diff / previous_nlv), 6)

    dca_amt = constitution.get_parameter_decimal("dca_amount_usd")
    dca_freq = str(constitution.parameters["dca_frequency"].value)
    active_preset = (
        constitution.allocation_strategy.active_preset
        if constitution.allocation_strategy is not None
        else ""
    )
    active_brokers = ", ".join(constitution.confirmed_baseline.active_brokers)
    basis_str = ", ".join(f"{b}={d}" for b, d in sorted(snapshot.broker_basis_dates.items()))
    staleness_warning = _compute_staleness_warning(snapshot) or ""
    discipline_note = _build_discipline_note(effective_shield, pdi_result)

    sp500_item = next(
        (v for v in (index_valuations or []) if v.etf_symbol.upper() == "VOO"), None
    )
    ndx_item = next(
        (v for v in (index_valuations or []) if v.etf_symbol.upper() == "QQQM"), None
    )

    shield_target_display: Decimal | None = None
    if effective_shield is not None:
        shield_target_display = (
            effective_shield.target_shield_after_deploy_pct
            if effective_shield.target_shield_after_deploy_pct is not None
            else effective_shield.shield_target_pct
        )

    now_ts = (generated_at or datetime.now(UTC)).astimezone(UTC)
    date_label = snapshot.as_of.date().isoformat()
    review_trigger_count = (
        len(knowledge_context.review_triggers) if knowledge_context is not None else 0
    )

    overview: list[list[Any]] = [
        ["Key", "Value", "指标说明", "备注"],
        ["as_of_date", date_label, "行情基准日", ""],
        ["updated_at", now_ts.strftime("%Y-%m-%d %H:%M UTC"), "同步时间", ""],
        ["execution_mode", constitution.execution_mode, "执行模式", "只给建议不自动下单"],
        ["status_level", status_level, "状态级别", ""],
        ["status_banner", status_banner, "状态横幅", ""],
        ["status_detail", status_detail, "状态说明", ""],
        [
            "total_nlv_usd",
            _to_float(snapshot.net_liquidation_value, ndigits=2),
            "总净值(含401k)",
            "USD",
        ],
        [
            "tradable_nlv_usd",
            _to_float(tradable_snapshot.net_liquidation_value, ndigits=2),
            "可交易净值(不含401k)",
            "参与 DCA/风控/PDI",
        ],
        ["k401_nlv_usd", _to_float(k401_nlv, ndigits=2), "401(k) 净值", "仅概览"],
        ["invested_value_usd", _to_float(snapshot.invested_value, ndigits=2), "持仓市值", "USD"],
        ["total_cash_usd", _to_float(snapshot.total_cash, ndigits=2), "现金/货币基金", "USD"],
        ["total_unrealized_pnl_usd", _to_float(total_pnl_usd, ndigits=2), "总未实现盈亏($)", "USD"],
        [
            "total_unrealized_pnl_pct",
            _to_float(total_pnl_ratio, ndigits=6),
            "总未实现盈亏(%)",
            "基于有成本标的",
        ],
        [
            "prev_as_of_date",
            previous_as_of.date().isoformat() if previous_as_of else "",
            "上期对比日期",
            "",
        ],
        ["nlv_delta_usd", delta_usd, "较上期涨跌($)", "USD"],
        ["nlv_delta_pct", delta_ratio, "较上期涨跌(%)", "ratio"],
        ["dq_status", snapshot.dq_report.status.value.upper(), "P0 数据质量", ""],
        ["active_brokers", active_brokers, "活跃券商", ""],
        ["broker_basis_dates", basis_str, "券商持仓基准日", ""],
        ["staleness_warning", staleness_warning, "同步新鲜度提醒", ""],
        ["discipline_note", discipline_note, "纪律提醒", ""],
        [
            "shield_regime",
            effective_shield.regime.value if effective_shield is not None else "DISABLED",
            "SGOV 护盾档位",
            "",
        ],
        [
            "shield_headline",
            effective_shield.headline if effective_shield is not None else "",
            "护盾摘要",
            "",
        ],
        [
            "benchmark_symbol",
            effective_shield.benchmark.benchmark_symbol if effective_shield is not None else "VOO",
            "基准 ETF",
            "",
        ],
        [
            "benchmark_price",
            (
                _to_float(effective_shield.benchmark.current_price, ndigits=2)
                if effective_shield is not None
                else ""
            ),
            "基准现价",
            "USD",
        ],
        [
            "benchmark_ath",
            (
                _to_float(effective_shield.benchmark.ath_price, ndigits=2)
                if effective_shield is not None
                else ""
            ),
            "基准历史高点(ATH)",
            "USD",
        ],
        [
            "benchmark_drawdown_ath_pct",
            (
                _pct_to_ratio(effective_shield.benchmark.drawdown_ath_pct)
                if effective_shield is not None
                else ""
            ),
            "距 ATH 回撤",
            "ratio",
        ],
        [
            "hy_oas_pct",
            (
                _pct_to_ratio(effective_shield.benchmark.hy_oas_pct)
                if effective_shield is not None
                else ""
            ),
            "FRED HY OAS 利差",
            ">=6.5% 亮黄灯",
        ],
        [
            "credit_risk_warning",
            bool(effective_shield.credit_risk_warning) if effective_shield is not None else False,
            "信用风险软刹车",
            "",
        ],
        [
            "shield_actual_pct",
            (
                _pct_to_ratio(effective_shield.shield_actual_pct)
                if effective_shield is not None
                else ""
            ),
            "SGOV 当前占比",
            "ratio",
        ],
        [
            "shield_target_pct",
            _pct_to_ratio(shield_target_display),
            "SGOV 目标占比",
            "ratio",
        ],
        [
            "shield_recommended_deploy_usd",
            (
                _to_float(effective_shield.recommended_deploy_usd, ndigits=2)
                if effective_shield is not None
                else 0.0
            ),
            "建议护盾部署($)",
            "RECOMMEND_ONLY",
        ],
        ["dca_budget_usd", _to_float(dca_amt, ndigits=2), "月度定投预算", "USD"],
        ["dca_frequency", dca_freq, "定投频率", ""],
        ["active_preset", active_preset, "当前配置预设", ""],
        [
            "rebalance_needed",
            bool(rebalance_report.needs_rebalance) if rebalance_report is not None else False,
            "5/25 再平衡触发",
            "",
        ],
        ["p1_alert_count", len(pdi_result.p1_alerts), "P1 风控告警数", ""],
        ["review_trigger_count", review_trigger_count, "复盘触发数", ""],
        [
            "sp500_pe",
            _to_float(sp500_item.pe_ttm, ndigits=2) if sp500_item else "",
            "标普500 PE",
            "",
        ],
        [
            "sp500_pe_pct",
            _pct_to_ratio(sp500_item.pe_percentile_pct) if sp500_item else "",
            "标普500 PE分位",
            "ratio",
        ],
        ["sp500_zone", sp500_item.temperature_zone if sp500_item else "未知", "标普500 温度", ""],
        ["ndx_pe", _to_float(ndx_item.pe_ttm, ndigits=2) if ndx_item else "", "纳指100 PE", ""],
        [
            "ndx_pe_pct",
            _pct_to_ratio(ndx_item.pe_percentile_pct) if ndx_item else "",
            "纳指100 PE分位",
            "ratio",
        ],
        ["ndx_zone", ndx_item.temperature_zone if ndx_item else "未知", "纳指100 温度", ""],
        ["goal_target_usd", 2000000.0, "退休目标金额", "USD"],
        ["goal_horizon_years", 15, "退休目标年限", "years"],
        ["goal_step_up_pct", 0.08, "月投年递增率", "ratio"],
        ["goal_baseline_return_pct", 0.075, "基准预期年化", "ratio"],
    ]

    if tax_report is not None:
        tax_data_status = "待补齐(暂估)" if tax_report.has_incomplete_data else "完整"
        overview.extend(
            [
                ["tax_year", tax_report.tax_year, "税务年度", ""],
                ["tax_days_left", tax_report.days_left_in_tax_year, "距年底天数", "days"],
                ["tax_ytd_sell_count", tax_report.ytd_sell_count, "RH本年应税卖出笔数", ""],
                [
                    "tax_ytd_sell_proceeds_usd",
                    _to_float(tax_report.ytd_net_proceeds_usd, ndigits=2),
                    "RH本年净卖出额",
                    "USD",
                ],
                [
                    "tax_ytd_matched_cost_basis_usd",
                    _to_float(tax_report.ytd_matched_cost_basis_usd, ndigits=2),
                    "RH已匹配成本",
                    "USD",
                ],
                [
                    "tax_basis_coverage_pct",
                    _pct_to_ratio(tax_report.basis_coverage_pct),
                    "成本覆盖率",
                    "ratio",
                ],
                [
                    "tax_stock_net_realized_usd",
                    _to_float(tax_report.stock_net_realized_gain_loss_usd, ndigits=2),
                    "股票已实现净盈亏",
                    "USD",
                ],
                [
                    "tax_option_count",
                    tax_report.option_closed_count + tax_report.option_expired_count,
                    "期权平仓/到期笔数",
                    "",
                ],
                [
                    "tax_option_realized_usd",
                    _to_float(tax_report.option_realized_gain_loss_usd, ndigits=2),
                    "期权已实现盈亏",
                    "USD",
                ],
                [
                    "tax_realized_st_usd",
                    _to_float(tax_report.realized_st_gain_loss_usd, ndigits=2),
                    "已实现短期盈亏",
                    "USD",
                ],
                [
                    "tax_realized_lt_usd",
                    _to_float(tax_report.realized_lt_gain_loss_usd, ndigits=2),
                    "已实现长期盈亏",
                    "USD",
                ],
                [
                    "tax_raw_net_realized_usd",
                    _to_float(tax_report.raw_net_realized_gain_loss_usd, ndigits=2),
                    "调整前已实现净盈亏",
                    "USD",
                ],
                [
                    "tax_net_realized_usd",
                    _to_float(tax_report.net_realized_gain_loss_usd, ndigits=2),
                    "已实现净盈亏(保守口径)",
                    "USD",
                ],
                ["tax_wash_sale_count", tax_report.wash_sale_count, "疑似洗售笔数", ""],
                [
                    "tax_wash_disallowed_usd",
                    _to_float(tax_report.wash_sale_disallowed_loss_usd, ndigits=2),
                    "洗售剔除亏损额",
                    "USD",
                ],
                [
                    "tax_est_owed_usd",
                    _to_float(tax_report.estimated_tax_owed_usd, ndigits=2),
                    "预计税负",
                    "USD",
                ],
                [
                    "tax_harvest_target_3k_usd",
                    _to_float(tax_report.loss_harvest_target_for_max_3k_usd, ndigits=2),
                    "满额$3K建议收割目标",
                    "USD",
                ],
                [
                    "tax_unrealized_loss_pool_usd",
                    _to_float(tax_report.total_unrealized_losses_usd, ndigits=2),
                    "可收割浮亏池",
                    "USD",
                ],
                [
                    "tax_prohibited_loss_pool_usd",
                    _to_float(tax_report.prohibited_unrealized_losses_usd, ndigits=2),
                    "禁止资产浮亏池",
                    "USD",
                ],
                [
                    "tax_max_potential_saving_usd",
                    _to_float(tax_report.max_potential_tax_saving_usd, ndigits=2),
                    "最大可省税额",
                    "USD",
                ],
                [
                    "tax_st_rate_pct",
                    _pct_to_ratio(tax_report.short_term_tax_rate_pct),
                    "假设短期税率",
                    "ratio",
                ],
                [
                    "tax_lt_rate_pct",
                    _pct_to_ratio(tax_report.long_term_tax_rate_pct),
                    "假设长期税率",
                    "ratio",
                ],
                [
                    "tax_carryforward_usd",
                    _to_float(tax_report.prior_year_loss_carryforward_usd, ndigits=2),
                    "上期结转亏损",
                    "USD",
                ],
                [
                    "tax_top_action",
                    tax_report.actions[0].title if tax_report.actions else "",
                    "首要省税行动",
                    "",
                ],
                ["tax_data_status", tax_data_status, "税务数据完整度", ""],
            ]
        )

    history_nlv_rows = _build_history_nlv_rows(
        snapshot=snapshot,
        tradable_snapshot=tradable_snapshot,
        history_rows=history_rows,
        effective_shield=effective_shield,
    )
    accounts = _build_accounts_table(snapshot)
    holdings = _build_holdings_table(
        snapshot=snapshot,
        pdi_result=pdi_result,
        constitution=constitution,
        observation_mode=observation_mode,
    )
    strategy_blocks = _build_strategy_blocks(
        pdi_result=pdi_result,
        constitution=constitution,
        dca_plan=dca_plan,
        rebalance_report=rebalance_report,
        effective_shield=effective_shield,
        knowledge_context=knowledge_context,
        index_valuations=index_valuations,
    )
    tax_blocks = _build_tax_blocks(tax_report)

    return DashboardPayload(
        generated_at=now_ts.isoformat(),
        as_of_date=date_label,
        overview=overview,
        history_nlv_rows=history_nlv_rows,
        accounts=accounts,
        holdings=holdings,
        strategy_blocks=strategy_blocks,
        tax_blocks=tax_blocks,
    )


def push_dashboard_to_sheets(
    payload: DashboardPayload,
    config: DashboardWebhookConfig,
    *,
    dry_run: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """POST ``DashboardPayload`` to a private Google Apps Script Webhook.

    Enables ``follow_redirects=True`` because Apps Script Web Apps return a 302 redirect
    to ``script.googleusercontent.com/macros/echo`` after executing ``doPost``.
    """
    if dry_run:
        return {"pushed": False, "dry_run": True}
    if not config.is_configured:
        raise ValueError(
            "DashboardWebhookConfig is incomplete; set GSHEETS_WEBHOOK_URL and "
            "GSHEETS_WEBHOOK_SECRET."
        )
    assert config.webhook_url is not None and config.webhook_secret is not None

    body = {
        "secret": config.webhook_secret,
        "payload": payload.model_dump(mode="json"),
    }

    def _send(http_client: httpx.Client) -> httpx.Response:
        return http_client.post(
            config.webhook_url,  # type: ignore[arg-type]
            json=body,
            timeout=config.timeout_seconds,
            follow_redirects=True,
        )

    try:
        if client is not None:
            resp = _send(client)
        else:
            with httpx.Client(follow_redirects=True, timeout=config.timeout_seconds) as owned:
                resp = _send(owned)
    except httpx.HTTPError as exc:
        raise RuntimeError(
            f"Google Sheets webhook request failed ({type(exc).__name__})."
        ) from None

    if resp.status_code < 200 or resp.status_code >= 300:
        raise RuntimeError(f"Google Sheets webhook returned HTTP {resp.status_code}.")

    try:
        result = resp.json()
    except ValueError as exc:
        raise RuntimeError("Google Sheets webhook returned non-JSON response.") from exc

    if not isinstance(result, dict) or result.get("ok") is not True:
        err_msg = result.get("error", "unknown_error") if isinstance(result, dict) else "invalid"
        sanitized = str(err_msg).replace(config.webhook_secret, "***")
        if config.webhook_url:
            sanitized = sanitized.replace(config.webhook_url, "***")
        raise RuntimeError(f"Google Sheets webhook rejected payload: {sanitized[:200]}")

    return {
        "pushed": True,
        "dry_run": False,
        "updated_tabs": result.get("updated_tabs", []),
        "history_rows_total": result.get("history_rows_total"),
    }
