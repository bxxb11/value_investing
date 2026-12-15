"""Deterministic monthly-compounding retirement trajectory engine (PRD v1.5 §2)."""

from __future__ import annotations

import math
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from investment_agent.goal_tracker.models import (
    GoalLeverSensitivity,
    GoalScenarioRow,
    GoalSimulationReport,
    ReturnScenario,
)

DEFAULT_RETURN_SCENARIOS: tuple[ReturnScenario, ...] = (
    ReturnScenario(label="保守", annual_return_pct=Decimal("6.20")),
    ReturnScenario(label="基准", annual_return_pct=Decimal("7.50")),
    ReturnScenario(label="进取", annual_return_pct=Decimal("9.50")),
    ReturnScenario(label="历史参考", annual_return_pct=Decimal("11.65")),
)


def _q0(val: Decimal | float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _q1(val: float) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def _project_future_value(
    initial_capital: float,
    monthly_contribution: float,
    annual_return_pct: float,
    horizon_years: int,
    *,
    annual_step_up_pct: float = 0.0,
) -> float:
    """Project nominal pre-tax value using monthly compounding (APR/12, end-of-month)."""
    months = max(0, horizon_years * 12)
    r_m = (annual_return_pct / 100.0) / 12.0
    step = annual_step_up_pct / 100.0
    balance = initial_capital
    for m in range(months):
        year_idx = m // 12
        contrib = monthly_contribution * ((1.0 + step) ** year_idx)
        balance = balance * (1.0 + r_m) + contrib
    return balance


def _required_monthly_contribution(
    initial_capital: float,
    target_usd: float,
    annual_return_pct: float,
    horizon_years: int,
) -> float:
    months = horizon_years * 12
    if months <= 0:
        return 0.0
    r_m = (annual_return_pct / 100.0) / 12.0
    if r_m <= 0:
        gap = max(0.0, target_usd - initial_capital)
        return gap / months
    growth = (1.0 + r_m) ** months
    pv_grown = initial_capital * growth
    if pv_grown >= target_usd:
        return 0.0
    annuity_factor = (growth - 1.0) / r_m
    return (target_usd - pv_grown) / annuity_factor


def _years_to_target(
    initial_capital: float,
    monthly_contribution: float,
    target_usd: float,
    annual_return_pct: float,
) -> float | None:
    if initial_capital >= target_usd:
        return 0.0
    r_m = (annual_return_pct / 100.0) / 12.0
    if r_m <= 0:
        if monthly_contribution <= 0:
            return None
        return (target_usd - initial_capital) / monthly_contribution / 12.0
    denom = initial_capital * r_m + monthly_contribution
    numer = target_usd * r_m + monthly_contribution
    if denom <= 0 or numer <= denom:
        return None
    months = math.log(numer / denom) / math.log(1.0 + r_m)
    return months / 12.0


def simulate_retirement_goal(
    *,
    active_initial_capital_usd: Decimal,
    active_initial_capital_label: str = "当前组合基线",
    monthly_contribution_usd: Decimal = Decimal("1300"),
    target_usd: Decimal = Decimal("2000000"),
    horizon_years: int = 15,
    contribution_step_up_pct: Decimal = Decimal("8.0"),
    as_of_date: date | None = None,
    include_prd_benchmarks: bool = True,
    return_scenarios: tuple[ReturnScenario, ...] = DEFAULT_RETURN_SCENARIOS,
    warnings: list[str] | None = None,
) -> GoalSimulationReport:
    """Run deterministic $2M retirement trajectory and three-lever sensitivity simulation."""
    ref_date = as_of_date or date.today()
    active_cap = float(active_initial_capital_usd)
    monthly_c = float(monthly_contribution_usd)
    target = float(target_usd)
    step_pct = float(contribution_step_up_pct)

    capital_tiers: list[tuple[str, Decimal]] = [
        (active_initial_capital_label, active_initial_capital_usd)
    ]
    if include_prd_benchmarks:
        if abs(active_cap - 200000.0) > 1.0:
            capital_tiers.append(("$200,000（PRD 口径中位）", Decimal("200000")))
        if abs(active_cap - 300000.0) > 1.0:
            capital_tiers.append(("$300,000（PRD 口径上限）", Decimal("300000")))

    rows: list[GoalScenarioRow] = []
    for cap_label, cap_dec in capital_tiers:
        cap_f = float(cap_dec)
        for scen in return_scenarios:
            r_pct = float(scen.annual_return_pct)
            fv = _project_future_value(cap_f, monthly_c, r_pct, horizon_years)
            fv_step = _project_future_value(
                cap_f, monthly_c, r_pct, horizon_years, annual_step_up_pct=step_pct
            )
            req_c = _required_monthly_contribution(cap_f, target, r_pct, horizon_years)
            yrs = _years_to_target(cap_f, monthly_c, target, r_pct)
            rows.append(
                GoalScenarioRow(
                    initial_capital_label=cap_label,
                    initial_capital_usd=cap_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP),
                    scenario_label=scen.label,
                    annual_return_pct=scen.annual_return_pct,
                    projected_value_usd=_q0(fv),
                    gap_to_target_usd=_q0(fv - target),
                    required_monthly_contribution_usd=_q0(req_c),
                    years_to_target=_q1(yrs) if yrs is not None else None,
                    step_up_projected_value_usd=_q0(fv_step),
                )
            )

    baseline_r = 7.50
    baseline_fv = _project_future_value(active_cap, monthly_c, baseline_r, horizon_years)
    baseline_fv_dec = _q0(baseline_fv)
    baseline_gap_dec = _q0(baseline_fv - target)

    # Three-lever sensitivity table (PRD v1.5 §2)
    step_up_fv = _q0(
        _project_future_value(
            active_cap, monthly_c, baseline_r, horizon_years, annual_step_up_pct=step_pct
        )
    )
    boosted_25_fv = _q0(
        _project_future_value(active_cap, monthly_c * 1.25, baseline_r, horizon_years)
    )
    aggressive_fv = _q0(
        _project_future_value(active_cap, monthly_c, 9.50, horizon_years)
    )
    plus_3y_fv = _q0(
        _project_future_value(active_cap, monthly_c, baseline_r, horizon_years + 3)
    )

    sensitivities = [
        GoalLeverSensitivity(
            lever_name="杠杆 1a：月定投立即提高 25%",
            description=f"固定月投从 ${monthly_c:,.0f} 提至 ${monthly_c * 1.25:,.0f}",
            baseline_outcome_usd=baseline_fv_dec,
            adjusted_outcome_usd=boosted_25_fv,
            delta_usd=boosted_25_fv - baseline_fv_dec,
        ),
        GoalLeverSensitivity(
            lever_name=f"杠杆 1b：月投每年递增 {contribution_step_up_pct:.0f}%",
            description="随收入增长逐年上调定投金额",
            baseline_outcome_usd=baseline_fv_dec,
            adjusted_outcome_usd=step_up_fv,
            delta_usd=step_up_fv - baseline_fv_dec,
        ),
        GoalLeverSensitivity(
            lever_name="杠杆 2：组合年化 7.5% → 9.5%（核心+卫星弹性）",
            description="在控制回撤纪律下验证风险预算提升对终值的影响",
            baseline_outcome_usd=baseline_fv_dec,
            adjusted_outcome_usd=aggressive_fv,
            delta_usd=aggressive_fv - baseline_fv_dec,
        ),
        GoalLeverSensitivity(
            lever_name=f"杠杆 3：目标年限延长 +3 年（{horizon_years} → {horizon_years + 3} 年）",
            description="延后目标节点以释放复利长尾效应",
            baseline_outcome_usd=baseline_fv_dec,
            adjusted_outcome_usd=plus_3y_fv,
            delta_usd=plus_3y_fv - baseline_fv_dec,
        ),
    ]

    return GoalSimulationReport(
        as_of_date=ref_date,
        target_usd=_q0(target_usd),
        horizon_years=horizon_years,
        monthly_contribution_usd=monthly_contribution_usd.quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        ),
        contribution_step_up_pct=contribution_step_up_pct,
        active_initial_capital_usd=active_initial_capital_usd.quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        ),
        active_initial_capital_label=active_initial_capital_label,
        baseline_return_pct=Decimal("7.50"),
        baseline_projected_value_usd=baseline_fv_dec,
        baseline_gap_to_target_usd=baseline_gap_dec,
        scenarios=rows,
        lever_sensitivities=sensitivities,
        warnings=list(warnings or []),
    )


def format_goal_simulation_markdown(report: GoalSimulationReport) -> str:
    """Render GoalSimulationReport as concise Chinese Markdown tables."""
    lines: list[str] = [
        (
            f"## {report.horizon_years} 年 ${report.target_usd:,.0f} "
            f"目标轨迹模拟 ({report.as_of_date})"
        ),
        (
            "**口径**：月度复利、税前名义回报 | 当前基准本金："
            f"**${report.active_initial_capital_usd:,.0f}**"
            f"（{report.active_initial_capital_label}） | "
            f"基准月投：**${report.monthly_contribution_usd:,.0f}/月**"
        ),
        (
            f"**基准情景（7.50% 年化）**：{report.horizon_years} 年终值 "
            f"**${report.baseline_projected_value_usd:,.0f}**（距目标 "
            f"{'+' if report.baseline_gap_to_target_usd >= 0 else ''}"
            f"${report.baseline_gap_to_target_usd:,.0f}）"
        ),
        "",
    ]

    if report.warnings:
        for w in report.warnings:
            lines.append(f"> ⚠️ {w}")
        lines.append("")

    lines.extend(
        [
            "### 1. 初始本金 × 年化回报情景矩阵",
            (
                "| 初始本金假设 | 情景（年化） | "
                f"维持 ${report.monthly_contribution_usd:,.0f}/月 终值 | "
                f"距 ${report.target_usd:,.0f} 缺口 | {report.horizon_years}年达标所需月投 | "
                f"维持现状达标年数 | 月投年增 {report.contribution_step_up_pct:.0f}% 终值 |"
            ),
            "| :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )

    for row in report.scenarios:
        gap_str = (
            f"+${row.gap_to_target_usd:,.0f}（盈余）"
            if row.gap_to_target_usd >= 0
            else f"-${abs(row.gap_to_target_usd):,.0f}"
        )
        yrs_str = f"{row.years_to_target} 年" if row.years_to_target is not None else "N/A"
        lines.append(
            f"| {row.initial_capital_label} | {row.scenario_label} ({row.annual_return_pct}%) | "
            f"${row.projected_value_usd:,.0f} | {gap_str} | "
            f"${row.required_monthly_contribution_usd:,.0f}/月 | {yrs_str} | "
            f"${row.step_up_projected_value_usd:,.0f} |"
        )

    lines.extend(
        [
            "",
            "### 2. 三杠杆敏感度对照（锚定 7.50% 基准情景）",
            "| 调整杠杆 | 说明 | 调整后终值 | 相对基准增量 |",
            "| :--- | :--- | ---: | ---: |",
        ]
    )
    for lv in report.lever_sensitivities:
        lines.append(
            f"| {lv.lever_name} | {lv.description} | "
            f"${lv.adjusted_outcome_usd:,.0f} | +${lv.delta_usd:,.0f} |"
        )

    lines.extend(
        [
            "",
            "**三杠杆纪律**：初始本金基线与储蓄率递增 > 低费核心宽基长期复利 > 卫星仓适度弹性；"
            "严禁寄望于 10% 卫星仓强行填平缺口。",
        ]
    )
    return "\n".join(lines)
