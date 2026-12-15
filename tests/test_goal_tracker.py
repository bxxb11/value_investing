"""Tests for the 15-year $2M retirement goal trajectory module (PRD v1.5 §2)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from investment_agent.cli import main as cli_main
from investment_agent.goal_tracker import (
    format_goal_simulation_markdown,
    simulate_retirement_goal,
)


def test_goal_tracker_matches_prd_v1_5_baseline_numbers() -> None:
    report = simulate_retirement_goal(
        active_initial_capital_usd=Decimal("106023"),
        active_initial_capital_label="$106,023（仅已知 RH 净值）",
        monthly_contribution_usd=Decimal("1300"),
        target_usd=Decimal("2000000"),
        horizon_years=15,
        contribution_step_up_pct=Decimal("8.0"),
        as_of_date=date(2026, 12, 15),
    )
    assert report.baseline_projected_value_usd == Decimal("755878")
    assert report.baseline_gap_to_target_usd == Decimal("-1244122")

    # 3 capital tiers x 4 return scenarios = 12 rows
    assert len(report.scenarios) == 12
    rh_base = [
        r
        for r in report.scenarios
        if "106,023" in r.initial_capital_label and r.scenario_label == "基准"
    ][0]
    assert rh_base.projected_value_usd == Decimal("755878")
    assert rh_base.required_monthly_contribution_usd == Decimal("5057")
    assert rh_base.years_to_target == Decimal("26.1")
    assert rh_base.step_up_projected_value_usd == Decimal("1026048")

    # 300K @ 11.65% produces surplus
    cap300_hist = [
        r
        for r in report.scenarios
        if r.initial_capital_usd == Decimal("300000") and r.scenario_label == "历史参考"
    ][0]
    assert cap300_hist.projected_value_usd == Decimal("2335910")
    assert cap300_hist.gap_to_target_usd > Decimal("0")

    # 3-lever sensitivity table present and markdown renders cleanly
    assert len(report.lever_sensitivities) == 4
    md = format_goal_simulation_markdown(report)
    assert "$755,878" in md
    assert "三杠杆敏感度对照" in md


def test_cli_simulate_goal_json_and_markdown() -> None:
    buf_json = StringIO()
    with patch("sys.stdout", buf_json):
        rc = cli_main(
            [
                "simulate-goal",
                "--initial-capital",
                "200000",
                "--format",
                "json",
            ]
        )
    assert rc == 0
    payload = json.loads(buf_json.getvalue())
    assert payload["active_initial_capital_usd"] == "200000"
    assert payload["baseline_projected_value_usd"] == "1044336"

    buf_md = StringIO()
    with patch("sys.stdout", buf_md):
        rc_md = cli_main(["simulate-goal", "--source", "csv", "--format", "markdown"])
    assert rc_md == 0
    md = buf_md.getvalue()
    assert "110,000" in md
    assert "fidelity" in md
