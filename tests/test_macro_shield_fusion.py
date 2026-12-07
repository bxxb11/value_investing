"""Tests for Scheme 5+3 Fusion: Multi-Sleeve Core ETF Routing + Tri-Factor SGOV Shield."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.cli import main as cli_main
from investment_agent.config.constitution import load_constitution
from investment_agent.data_sources.macro_signals import (
    MacroTriFactorSnapshot,
    StaticMacroSignalsProvider,
    parse_latest_fred_csv,
)
from investment_agent.models.domain import (
    Account,
    AssetType,
    Broker,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import ValuationAnchor
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
from investment_agent.strategy import (
    ShieldRegime,
    check_rebalance_5_25,
    evaluate_shield_deployment,
    format_strategy_markdown,
    route_monthly_dca,
)


def _make_snapshot(
    *,
    holdings: list[tuple[str, AssetType, Decimal]],
    cash_amt: Decimal,
):
    as_of = datetime(2026, 12, 6, 16, 0, tzinfo=UTC)
    ref_date = date(2026, 12, 6)
    acct = Account(account_id="robinhood_RH-1", broker=Broker.ROBINHOOD)
    positions = []
    prices = []
    for sym, atype, mval in holdings:
        px = Decimal("100")
        positions.append(
            Position(
                account_id="robinhood_RH-1",
                broker=Broker.ROBINHOOD,
                symbol=sym,
                asset_type=atype,
                quantity=mval / px,
                average_cost=px,
                market_price=px,
                market_value=mval,
                as_of=as_of,
                source="test",
            )
        )
        prices.append(MarketPrice(symbol=sym, price_date=ref_date, close_price=px))
    cash = [
        CashBalance(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            amount=cash_amt,
            as_of=as_of,
            source="test",
        )
    ]
    return build_portfolio_snapshot(
        accounts=[acct],
        positions=positions,
        cash_balances=cash,
        market_prices=prices,
        as_of=as_of,
        reference_date=ref_date,
    )


def _standard_100k_snapshot(*, sgov_usd: Decimal = Decimal("5000")):
    """$100,000 portfolio with underweight VOO/QQQM/SCHD/VXUS + Satellite NVDA + prohibited TQQQ."""
    voo_usd = Decimal("28000") + (Decimal("5000") - sgov_usd)
    return _make_snapshot(
        holdings=[
            ("VOO", AssetType.ETF, voo_usd),
            ("QQQM", AssetType.ETF, Decimal("18000")),
            ("SCHD", AssetType.ETF, Decimal("10000")),
            ("VXUS", AssetType.ETF, Decimal("6000")),
            ("SGOV", AssetType.ETF, sgov_usd),
            ("NVDA", AssetType.EQUITY, Decimal("30000")),
            ("TQQQ", AssetType.ETF, Decimal("3000")),
        ],
        cash_amt=Decimal("0"),
    )


def test_parse_latest_fred_csv_skips_missing_dots() -> None:
    csv_body = (
        "observation_date,BAA10Y\n"
        "2026-12-01,1.48\n"
        "2026-12-02,1.524\n"
        "2026-12-03,.\n"
        "2026-12-04,\n"
    )
    parsed = parse_latest_fred_csv(csv_body)
    assert parsed == ("2026-12-02", Decimal("1.52"))
    assert parse_latest_fred_csv("observation_date,BAA10Y\n2026-12-01,.\n") is None


def test_normal_hold_and_yield_curve_caution() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _standard_100k_snapshot(sgov_usd=Decimal("5000"))
    macro = MacroTriFactorSnapshot(
        benchmark_symbol="VOO",
        benchmark_price=Decimal("680.00"),
        benchmark_ath=Decimal("700.00"),
        benchmark_drawdown_pct=Decimal("-2.86"),
        vix=Decimal("18.50"),
        baa10y_spread_pct=Decimal("1.65"),
        t10y2y_spread_pct=Decimal("-0.30"),
        real_10y_yield_pct=Decimal("2.10"),
        valuation_multiple=Decimal("25.00"),
        ecy_pct=Decimal("1.90"),
    )
    plan = evaluate_shield_deployment(snap, constitution, macro)
    assert plan.regime == ShieldRegime.NORMAL_HOLD
    assert plan.is_actionable_deployment is False
    assert plan.recommended_deploy_usd == Decimal("0")
    assert any("yield curve inverted" in n for n in plan.notes)


def test_t1_valuation_gate_blocks_overvalued_drawdown() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _standard_100k_snapshot(sgov_usd=Decimal("5000"))
    macro = MacroTriFactorSnapshot(
        benchmark_symbol="VOO",
        benchmark_price=Decimal("581.00"),
        benchmark_ath=Decimal("700.00"),
        benchmark_drawdown_pct=Decimal("-17.00"),
        vix=Decimal("26.00"),
        baa10y_spread_pct=Decimal("2.20"),
        ecy_pct=Decimal("1.40"),  # < 2.0% valuation gate -> hold fire!
    )
    plan = evaluate_shield_deployment(snap, constitution, macro)
    assert plan.regime == ShieldRegime.NORMAL_HOLD
    assert plan.is_actionable_deployment is False
    assert plan.recommended_deploy_usd == Decimal("0")
    assert len(plan.suppressed_conditions) == 1
    assert "valuation gate" in plan.suppressed_conditions[0]


@pytest.mark.parametrize(
    ("macro_kwargs", "expected_snippet"),
    [
        (
            {
                "baa10y_spread_pct": Decimal("3.10"),
                "vix": Decimal("22.00"),
                "benchmark_drawdown_pct": Decimal("-8.00"),
                "ecy_pct": Decimal("1.50"),
            },
            "BAA10Y",
        ),
        (
            {
                "baa10y_spread_pct": Decimal("2.10"),
                "vix": Decimal("36.50"),
                "benchmark_drawdown_pct": Decimal("-11.00"),
                "ecy_pct": Decimal("1.50"),
            },
            "VIX",
        ),
        (
            {
                "baa10y_spread_pct": Decimal("2.10"),
                "vix": Decimal("25.00"),
                "benchmark_drawdown_pct": Decimal("-16.00"),
                "ecy_pct": Decimal("2.40"),
            },
            "ECY 2.40%",
        ),
    ],
)
def test_t1_triggers_and_routes_to_underweight_core_etfs(
    macro_kwargs: dict[str, Decimal],
    expected_snippet: str,
) -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _standard_100k_snapshot(sgov_usd=Decimal("5000"))
    macro = MacroTriFactorSnapshot(benchmark_symbol="VOO", **macro_kwargs)

    plan = evaluate_shield_deployment(snap, constitution, macro)
    assert plan.regime == ShieldRegime.DEPLOY_T1
    assert plan.is_actionable_deployment is True
    # Deployable shield = (5.0% - 0.5%) * $100,000 = $4,500; T1 deploys 40% = $1,800.00
    assert plan.deployable_shield_usd == Decimal("4500.00")
    assert plan.recommended_deploy_usd == Decimal("1800.00")
    assert sum((ln.allocated_usd for ln in plan.deployment_lines), Decimal("0")) == Decimal(
        "1800.00"
    )
    assert any(expected_snippet in c for c in plan.triggered_conditions)

    routed_syms = {ln.symbol for ln in plan.deployment_lines}
    assert routed_syms.issubset({"VOO", "QQQM", "SCHD", "VXUS"})
    assert "NVDA" not in routed_syms
    assert "TQQQ" not in routed_syms
    assert "SATELLITE" not in routed_syms


def test_t2_systemic_crisis_overrides_valuation_gate() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _standard_100k_snapshot(sgov_usd=Decimal("5000"))
    macro = MacroTriFactorSnapshot(
        benchmark_symbol="VOO",
        benchmark_drawdown_pct=Decimal("-26.50"),
        vix=Decimal("46.00"),
        baa10y_spread_pct=Decimal("3.65"),
        ecy_pct=Decimal("0.90"),  # Even with low ECY, T2 systemic crisis deploys!
    )
    plan = evaluate_shield_deployment(snap, constitution, macro)
    assert plan.regime == ShieldRegime.DEPLOY_T2
    assert plan.is_actionable_deployment is True
    # Deployable shield = $4,500; T2 deploys 55% = $2,475.00
    assert plan.recommended_deploy_usd == Decimal("2475.00")
    assert sum((ln.allocated_usd for ln in plan.deployment_lines), Decimal("0")) == Decimal(
        "2475.00"
    )


def test_refill_gate_pauses_during_drawdown_and_resumes_when_calm() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # Portfolio has only 2.0% SGOV (below 5% floor, e.g., after T1/T2 deployment)
    snap_low_shield = _standard_100k_snapshot(sgov_usd=Decimal("2000"))

    # Case A: Market still in -7.5% drawdown -> RECOVERY_HOLD pauses SGOV refill!
    macro_not_calm = MacroTriFactorSnapshot(
        benchmark_symbol="VOO",
        benchmark_drawdown_pct=Decimal("-7.50"),
        vix=Decimal("21.00"),
        baa10y_spread_pct=Decimal("2.10"),
        ecy_pct=Decimal("2.10"),
    )
    dca_paused = route_monthly_dca(snap_low_shield, constitution, macro_signals=macro_not_calm)
    assert dca_paused.shield_plan is not None
    assert dca_paused.shield_plan.regime == ShieldRegime.RECOVERY_HOLD
    assert dca_paused.shield_plan.refill_paused is True
    assert dca_paused.cash_floor_priority_triggered is False
    assert all(ln.symbol != "SGOV" for ln in dca_paused.lines)
    assert sum((ln.allocated_usd for ln in dca_paused.lines), Decimal("0")) == Decimal("1300.00")

    # Case B: Market recovered (DD > -5% AND BAA10Y < 2.6%) -> REFILL_SHIELD refills SGOV first!
    macro_calm = MacroTriFactorSnapshot(
        benchmark_symbol="VOO",
        benchmark_drawdown_pct=Decimal("-2.10"),
        vix=Decimal("15.50"),
        baa10y_spread_pct=Decimal("1.60"),
        ecy_pct=Decimal("2.00"),
    )
    dca_refill = route_monthly_dca(snap_low_shield, constitution, macro_signals=macro_calm)
    assert dca_refill.shield_plan is not None
    assert dca_refill.shield_plan.regime == ShieldRegime.REFILL_SHIELD
    assert dca_refill.shield_plan.refill_paused is False
    assert dca_refill.cash_floor_priority_triggered is True
    assert dca_refill.lines[0].symbol == "SGOV"
    assert dca_refill.lines[0].allocated_usd == Decimal("1300.00")


def test_daily_briefing_escalates_on_t1_shield_deploy() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _make_snapshot(
        holdings=[
            ("VOO", AssetType.ETF, Decimal("60000")),
            ("VXUS", AssetType.ETF, Decimal("30000")),
        ],
        cash_amt=Decimal("10000"),
    )
    pdi = evaluate_portfolio_decisions(
        snap,
        constitution,
        valuations={
            "VOO": ValuationAnchor(
                symbol="VOO",
                bear_value=Decimal("80"),
                base_value=Decimal("110"),
                bull_value=Decimal("130"),
            )
        },
    )

    # Calm macro -> stays No Action Required, includes Macro Tri-Factor card
    calm_macro = MacroTriFactorSnapshot(
        benchmark_symbol="VOO",
        benchmark_drawdown_pct=Decimal("-2.00"),
        vix=Decimal("16.00"),
        baa10y_spread_pct=Decimal("1.55"),
        ecy_pct=Decimal("2.20"),
    )
    dca_calm = route_monthly_dca(snap, constitution, macro_signals=calm_macro)
    reb = check_rebalance_5_25(snap, constitution)
    doc_calm = generate_daily_briefing(
        snap, pdi, constitution, dca_plan=dca_calm, rebalance_report=reb
    )
    assert doc_calm.is_no_action is True
    assert "No Action Required" in doc_calm.subject
    assert "NORMAL_HOLD" in doc_calm.html_body
    assert "宏观三因子安全垫看板" in doc_calm.text_body

    # T1 macro stress -> flips is_no_action to False with prominent SHIELD DEPLOY T1 alert!
    stress_macro = MacroTriFactorSnapshot(
        benchmark_symbol="VOO",
        benchmark_drawdown_pct=Decimal("-12.00"),
        vix=Decimal("37.00"),
        baa10y_spread_pct=Decimal("3.20"),
        ecy_pct=Decimal("2.40"),
    )
    dca_stress = route_monthly_dca(snap, constitution, macro_signals=stress_macro)
    doc_alert = generate_daily_briefing(
        snap, pdi, constitution, dca_plan=dca_stress, rebalance_report=reb
    )
    assert doc_alert.is_no_action is False
    assert "[SHIELD DEPLOY T1]" in doc_alert.subject
    assert "SHIELD DEPLOY ALERT (DEPLOY_T1)" in doc_alert.html_body
    assert "RECOMMEND_ONLY" in doc_alert.text_body
    md = format_strategy_markdown(dca_stress, reb)
    assert "建议从 SGOV 切出部署金额" in md


def test_cli_macro_shield_and_route_dca_offline_with_cape_override(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc1 = cli_main(
        [
            "macro-shield",
            "--source",
            "csv",
            "--offline",
            "--cape",
            "35",
            "--format",
            "json",
        ]
    )
    assert rc1 == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["regime"] == "NORMAL_HOLD"
    assert payload["macro_signals"]["valuation_multiple"] == "35.00"
    # ECY = 100/35 - 2.15 = 2.857 - 2.15 = 0.71%
    assert payload["macro_signals"]["ecy_pct"] == "0.71"

    rc2 = cli_main(["route-dca", "--source", "csv", "--offline", "--format", "markdown"])
    assert rc2 == 0
    md_out = capsys.readouterr().out
    assert "宏观三因子安全垫看板" in md_out

    # Verify StaticMacroSignalsProvider honours cape_override deterministically
    static_p = StaticMacroSignalsProvider(
        MacroTriFactorSnapshot(real_10y_yield_pct=Decimal("2.00"))
    )
    snap_ov = static_p.fetch_macro_signals(cape_override=Decimal("25"))
    assert snap_ov.ecy_pct == Decimal("2.00")
