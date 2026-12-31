"""Tests for PRD v1.6 pure-deficit DCA routing, 5/25 rebalancing, and 52W drawdown SGOV shield."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from investment_agent.cli import main
from investment_agent.config.constitution import load_constitution
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
from investment_agent.strategy import (
    BenchmarkDrawdownSnapshot,
    ShieldRegime,
    SleeveDriftStatus,
    check_rebalance_5_25,
    evaluate_shield_deployment,
    route_monthly_dca,
)


def _build_strategy_snapshot(
    *,
    voo_val: Decimal = Decimal("20000"),
    qqqm_val: Decimal = Decimal("10000"),
    cgdv_val: Decimal = Decimal("15000"),
    vxus_val: Decimal = Decimal("0"),
    sgov_val: Decimal = Decimal("5000"),
    nvda_val: Decimal = Decimal("45000"),
    tqqq_val: Decimal = Decimal("5000"),
    cash_val: Decimal = Decimal("0"),
):
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    acct = Account(
        account_id="robinhood_taxable",
        broker="robinhood",
        account_name="Robinhood Taxable",
        account_type=AccountType.TAXABLE,
    )
    items = [
        ("VOO", AssetType.ETF, voo_val, Decimal("500")),
        ("QQQM", AssetType.ETF, qqqm_val, Decimal("200")),
        ("CGDV", AssetType.ETF, cgdv_val, Decimal("50")),
        ("VXUS", AssetType.ETF, vxus_val, Decimal("60")),
        ("SGOV", AssetType.ETF, sgov_val, Decimal("100")),
        ("NVDA", AssetType.EQUITY, nvda_val, Decimal("150")),
        ("TQQQ", AssetType.ETF, tqqq_val, Decimal("50")),
    ]
    positions: list[Position] = []
    prices: list[MarketPrice] = []
    for sym, atype, val, px in items:
        if val <= 0:
            continue
        positions.append(
            Position(
                account_id="robinhood_taxable",
                broker="robinhood",
                symbol=sym,
                asset_type=atype,
                quantity=(val / px),
                cost_basis=val,
                market_price=px,
                market_value=val,
                as_of=as_of,
                source="test",
            )
        )
        prices.append(
            MarketPrice(
                symbol=sym,
                price_date=date(2026, 11, 27),
                close_price=px,
                currency="USD",
                source="test",
            )
        )
    cash = CashBalance(
        account_id="robinhood_taxable",
        broker="robinhood",
        amount=cash_val,
        as_of=as_of,
        source="test",
    )
    return build_portfolio_snapshot(
        accounts=[acct],
        positions=positions,
        cash_balances=[cash],
        market_prices=prices,
        reference_date=date(2026, 11, 27),
    )


def test_pure_deficit_dca_routing_and_rebalance_5_25() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _build_strategy_snapshot()

    plan = route_monthly_dca(snap, constitution, amount_usd=Decimal("1300"))
    assert plan.active_preset == "aggressive_compounder_80_5_15"
    assert sum((ln.allocated_usd for ln in plan.lines), Decimal("0")) == Decimal("1300.00")
    # CGDV counts as SCHD proxy (15% == 15% target), so SCHD gets $0; SATELLITE never gets DCA
    routed_syms = {ln.symbol for ln in plan.lines}
    assert "SCHD" not in routed_syms
    assert "SATELLITE" not in routed_syms
    assert {"VOO", "QQQM", "VXUS"}.issubset(routed_syms)

    reb = check_rebalance_5_25(snap, constitution)
    assert reb.needs_rebalance is True
    assert "TQQQ" in reb.prohibited_holdings
    by_sleeve = {s.sleeve: s for s in reb.sleeves}
    assert by_sleeve["SCHD"].status == SleeveDriftStatus.ON_TARGET
    assert by_sleeve["SATELLITE"].status == SleeveDriftStatus.OVERWEIGHT_BREACH


def test_ath_drawdown_shield_target_cap_idempotency_and_hy_oas_soft_brake() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap_5pct = _build_strategy_snapshot(sgov_val=Decimal("5000"))  # 5.0% of $100k

    # -10% routine pullback must NOT trigger deployment
    b10 = BenchmarkDrawdownSnapshot(
        as_of=snap_5pct.as_of,
        benchmark_symbol="VOO",
        current_price=Decimal("450"),
        ath_price=Decimal("500"),
        drawdown_ath_pct=Decimal("-10.00"),
        hy_oas_pct=Decimal("3.80"),
        hy_oas_date="2026-12-18",
    )
    p10 = evaluate_shield_deployment(snap_5pct, constitution, b10)
    assert p10.regime == ShieldRegime.NORMAL_HOLD
    assert p10.is_actionable_deployment is False
    assert p10.recommended_deploy_usd == Decimal("0.00")
    assert p10.credit_risk_warning is False

    # -15% -> T1 brings SGOV from 5.0% to 3.5% = $1,500
    b15 = b10.model_copy(update={"drawdown_ath_pct": Decimal("-15.00")})
    p15 = evaluate_shield_deployment(snap_5pct, constitution, b15)
    assert p15.regime == ShieldRegime.DEPLOY_T1
    assert p15.target_shield_after_deploy_pct == Decimal("3.50")
    assert p15.is_actionable_deployment is True
    assert p15.recommended_deploy_usd == Decimal("1500.00")

    # Idempotency: once SGOV is already at 3.5%, staying at -15% MUST NOT fire again ($0)
    snap_3_5pct = _build_strategy_snapshot(
        voo_val=Decimal("21500"), sgov_val=Decimal("3500")
    )  # 3.5% of $100k
    p15_repeat = evaluate_shield_deployment(snap_3_5pct, constitution, b15)
    assert p15_repeat.regime == ShieldRegime.DEPLOY_T1
    assert p15_repeat.is_actionable_deployment is False
    assert p15_repeat.recommended_deploy_usd == Decimal("0.00")
    assert "无需重复开火" in p15_repeat.headline

    # -20% -> T2 brings SGOV from 3.5% to 2.0% = $1,500
    b20 = b10.model_copy(update={"drawdown_ath_pct": Decimal("-20.00")})
    p20 = evaluate_shield_deployment(snap_3_5pct, constitution, b20)
    assert p20.regime == ShieldRegime.DEPLOY_T2
    assert p20.target_shield_after_deploy_pct == Decimal("2.00")
    assert p20.recommended_deploy_usd == Decimal("1500.00")

    # -25% -> T3 brings SGOV from 5.0% to 0.5% floor = $4,500
    b25 = b10.model_copy(update={"drawdown_ath_pct": Decimal("-25.00")})
    p25 = evaluate_shield_deployment(snap_5pct, constitution, b25)
    assert p25.regime == ShieldRegime.DEPLOY_T3
    assert p25.target_shield_after_deploy_pct == Decimal("0.50")
    assert p25.recommended_deploy_usd == Decimal("4500.00")
    routed_total = sum((ln.allocated_usd for ln in p25.deployment_lines), Decimal("0"))
    assert routed_total == Decimal("4500.00")

    # HY OAS >= 6.5% triggers soft-brake warning WITHOUT zeroing recommended_deploy_usd
    b15_stress = b15.model_copy(update={"hy_oas_pct": Decimal("6.85")})
    p15_stress = evaluate_shield_deployment(snap_5pct, constitution, b15_stress)
    assert p15_stress.credit_risk_warning is True
    assert "6.85%" in p15_stress.credit_risk_message
    assert p15_stress.is_actionable_deployment is True
    assert p15_stress.recommended_deploy_usd == Decimal("1500.00")

    # Graceful fallback when HY OAS is None
    b15_no_fred = b15.model_copy(update={"hy_oas_pct": None, "hy_oas_date": None})
    p15_no_fred = evaluate_shield_deployment(snap_5pct, constitution, b15_no_fred)
    assert p15_no_fred.credit_risk_warning is False
    assert p15_no_fred.recommended_deploy_usd == Decimal("1500.00")


def test_cli_route_dca_and_macro_shield_offline(capsys, tmp_path: Path) -> None:
    cfg = tmp_path / "constitution.yaml"
    cfg.write_text(Path("config/investment_constitution.yaml").read_text(encoding="utf-8"))

    rc_dca = main(
        ["route-dca", "--config", str(cfg), "--source", "csv", "--offline", "--format", "json"]
    )
    assert rc_dca == 0
    dca_out = json.loads(capsys.readouterr().out)
    assert dca_out["active_preset"] == "aggressive_compounder_80_5_15"

    rc_sh = main(
        ["macro-shield", "--config", str(cfg), "--source", "csv", "--offline", "--format", "json"]
    )
    assert rc_sh == 0
    sh_out = json.loads(capsys.readouterr().out)
    assert sh_out["regime"] in {r.value for r in ShieldRegime}


def test_index_valuation_thermometer_rendering_and_graceful_fallback() -> None:
    from investment_agent.briefing.generator import _render_index_valuations_html
    from investment_agent.data_sources.market_data import fetch_core_index_valuations
    from investment_agent.strategy.models import IndexValuationSnapshot

    offline_items = fetch_core_index_valuations(offline=True)
    assert len(offline_items) == 4
    assert [i.etf_symbol for i in offline_items] == ["VOO", "QQQM", "SCHD", "VXUS"]
    assert all(i.display_only is True for i in offline_items)
    assert offline_items[0].temperature_zone == "偏低"
    assert offline_items[1].temperature_zone == "偏低"
    assert offline_items[2].valuation_method == "dividend_yield_percentile"
    assert offline_items[3].valuation_method == "dividend_yield_percentile"
    assert all(i.compact_price_band for i in offline_items)

    html = _render_index_valuations_html(offline_items)
    assert "🌡️ 宽基指数估值温度计（Display-Only）" in html
    assert "标普500" in html and "VOO" in html
    assert "纳指100" in html and "QQQM" in html
    assert "SCHD" in html and "VXUS" in html
    assert "绝不因高估卖出核心 ETF" in html

    # Graceful N/A fallback when fetch fails
    failed = IndexValuationSnapshot(
        index_code="SP500",
        etf_symbol="VOO",
        name="标普500",
        fetch_error="拉取失败: URLError",
    )
    assert failed.temperature_zone == "未知"
    html_fail = _render_index_valuations_html([failed])
    assert "N/A" in html_fail
    assert "拉取失败: URLError" in html_fail


def test_dividend_yield_bands_inverted_percentile() -> None:
    from datetime import date, timedelta

    from investment_agent.data_sources.market_data import (
        compute_dividend_yield_bands_from_series,
    )

    start = date(2020, 1, 1)
    # Build 6 years of weekly points with steady $1.00 quarterly dividend ($4.00/yr)
    # Price drops at the end => dividend yield spikes => cheap ("偏低")
    cheap_series: list[tuple[date, Decimal, Decimal]] = []
    expensive_series: list[tuple[date, Decimal, Decimal]] = []
    for i in range(312):
        d = start + timedelta(days=i * 7)
        div = Decimal("1.00") if i % 13 == 0 else Decimal("0")
        base_px = Decimal("80") + Decimal(i % 20) * Decimal("2")  # 80..118
        cheap_px = Decimal("70") if i >= 308 else base_px
        expensive_px = Decimal("150") if i >= 308 else base_px
        cheap_series.append((d, cheap_px, div))
        expensive_series.append((d, expensive_px, div))

    snap_cheap = compute_dividend_yield_bands_from_series(
        cheap_series, etf_symbol="SCHD", name="红利ETF"
    )
    assert snap_cheap.valuation_method == "dividend_yield_percentile"
    assert snap_cheap.display_only is True
    assert snap_cheap.effective_percentile_pct is not None
    assert snap_cheap.effective_percentile_pct < Decimal("30")
    assert snap_cheap.temperature_zone == "偏低"
    assert snap_cheap.cheap_upper_price is not None
    assert snap_cheap.fair_mid_price is not None
    assert snap_cheap.expensive_lower_price is not None
    assert (
        snap_cheap.cheap_upper_price
        < snap_cheap.fair_mid_price
        < snap_cheap.expensive_lower_price
    )

    snap_exp = compute_dividend_yield_bands_from_series(
        expensive_series, etf_symbol="SCHD", name="红利ETF"
    )
    assert snap_exp.effective_percentile_pct is not None
    assert snap_exp.effective_percentile_pct > Decimal("70")
    assert snap_exp.temperature_zone == "偏高"


