"""Tests for Phase 2.6 flexible Step A allocation, DCA routing, 5/25 rebalance, and bug fixes."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from investment_agent.cli import main as cli_main
from investment_agent.config.constitution import load_constitution
from investment_agent.data_sources.diagnostics_provider import (
    RawDiagnosticsInput,
    StaticDiagnosticsDataProvider,
    normalize_yfinance_symbol,
)
from investment_agent.diagnostics import (
    ValuationRegime,
    run_diagnostics,
)
from investment_agent.diagnostics.indicators import (
    classify_valuation_regime,
    compute_etf_dual_pe_with_outliers,
)
from investment_agent.diagnostics.models import ConfidenceLevel
from investment_agent.models.domain import (
    Account,
    AssetType,
    Broker,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import PDIAction, ResolutionPriority
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
from investment_agent.strategy import check_rebalance_5_25, route_monthly_dca


def _make_portfolio_snapshot(
    *,
    holdings: list[tuple[str, AssetType, Decimal]],
    cash_amt: Decimal,
):
    as_of = datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
    ref_date = date(2026, 11, 30)
    acct = Account(account_id="robinhood_RH-1", broker=Broker.ROBINHOOD)
    positions = []
    prices = []
    for sym, atype, mval in holdings:
        px = Decimal("100")
        qty = mval / px
        positions.append(
            Position(
                account_id="robinhood_RH-1",
                broker=Broker.ROBINHOOD,
                symbol=sym,
                asset_type=atype,
                quantity=qty,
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


def test_flexible_allocation_presets_and_overrides() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    assert constitution.allocation_strategy is not None
    assert constitution.allocation_strategy.active_preset == "aggressive_compounder_80_5_15"

    sleeves = constitution.allocation_strategy.resolved_sleeves()
    assert sleeves["VOO"].target_pct == Decimal("35")
    assert sleeves["QQQM"].target_pct == Decimal("20")
    assert sleeves["SCHD"].target_pct == Decimal("15")
    assert sleeves["VXUS"].target_pct == Decimal("10")
    assert sleeves["SGOV"].target_pct == Decimal("5")
    assert sleeves["SATELLITE"].target_pct == Decimal("15")

    # Apply valid custom overrides
    constitution.allocation_strategy.custom_overrides = {
        "VOO": Decimal("40"),
        "QQQM": Decimal("15"),
    }
    overridden = constitution.allocation_strategy.resolved_sleeves()
    assert overridden["VOO"].target_pct == Decimal("40")
    assert overridden["QQQM"].target_pct == Decimal("15")

    # Invalid sum != 100% fails validation
    constitution.allocation_strategy.custom_overrides = {"VOO": Decimal("50")}
    with pytest.raises(ValueError, match="must sum to 100%"):
        constitution.allocation_strategy.resolved_sleeves()


def test_normalize_yfinance_symbol_preserves_international_suffixes() -> None:
    assert normalize_yfinance_symbol("BRK.B") == "BRK-B"
    assert normalize_yfinance_symbol("BF.B") == "BF-B"
    assert normalize_yfinance_symbol("2330.TW") == "2330.TW"
    assert normalize_yfinance_symbol("SHEL.L") == "SHEL.L"
    assert normalize_yfinance_symbol("ASML.AS") == "ASML.AS"
    assert normalize_yfinance_symbol("0700.HK") == "0700.HK"


def test_true_fund_coverage_and_20_80_thresholds() -> None:
    # Constituents sum to 0.20 (20% of fund) -> true_fund_coverage_pct = 20.0, not 100.0
    dual = compute_etf_dual_pe_with_outliers(
        [("AAPL", 0.12, 30.0, 25.0), ("MSFT", 0.08, 32.0, 28.0)]
    )
    assert dual["coverage_pct"] == 100.0
    assert dual["true_fund_coverage_pct"] == 20.0

    assert classify_valuation_regime(22.0, 22.0) == ValuationRegime.FAIR
    assert classify_valuation_regime(18.0, 19.0) == ValuationRegime.UNDERVALUED
    assert classify_valuation_regime(78.0, 78.0) == ValuationRegime.FAIR
    assert classify_valuation_regime(82.0, 85.0) == ValuationRegime.OVERVALUED

    provider = StaticDiagnosticsDataProvider(
        inputs={
            "VXUS": RawDiagnosticsInput(
                symbol="VXUS",
                asset_class="ETF",
                current_price=Decimal("79.5"),
                daily_closes=[75.0 + i * 0.02 for i in range(260)],
                weekly_closes=[74.0 + i * 0.1 for i in range(60)],
                trailing_pe=16.5,
                forward_pe=14.8,
                historical_pe_5y=[14.0, 15.0, 16.0, 17.0, 18.0],
                etf_coverage_pct=100.0,
                true_fund_coverage_pct=12.0,
            )
        }
    )
    rep = run_diagnostics(["VXUS"], provider=provider)
    assert rep.diagnostics[0].confidence == ConfidenceLevel.LOW


def test_pdi_protects_core_etf_from_p3_trim_and_flags_prohibited_etf() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _make_portfolio_snapshot(
        holdings=[
            ("VOO", AssetType.ETF, Decimal("7000")),
            ("TQQQ", AssetType.ETF, Decimal("2000")),
        ],
        cash_amt=Decimal("91000"),
    )
    provider = StaticDiagnosticsDataProvider(
        inputs={
            "VOO": RawDiagnosticsInput(
                symbol="VOO",
                asset_class="ETF",
                current_price=Decimal("670"),
                daily_closes=[600.0 + i * 0.25 for i in range(260)],
                weekly_closes=[580.0 + i * 1.2 for i in range(60)],
                trailing_pe=28.0,
                forward_pe=24.0,
                historical_pe_5y=[19.0, 21.0, 23.0, 24.0, 25.0],
                true_fund_coverage_pct=36.0,
            ),
            "TQQQ": RawDiagnosticsInput(
                symbol="TQQQ",
                asset_class="ETF",
                current_price=Decimal("80"),
                daily_closes=[70.0 + i * 0.04 for i in range(260)],
                weekly_closes=[68.0 + i * 0.2 for i in range(60)],
            ),
        }
    )
    diag = run_diagnostics(["VOO", "TQQQ"], provider=provider, as_of=snap.as_of)
    pdi = evaluate_portfolio_decisions(snap, constitution, diagnostics=diag)
    by_sym = {r.symbol: r for r in pdi.recommendations}

    assert by_sym["VOO"].action == PDIAction.HOLD
    assert "Core ETF P3 protection" in by_sym["VOO"].conflict_resolution_note
    assert by_sym["TQQQ"].action == PDIAction.EXIT_REVIEW
    assert by_sym["TQQQ"].resolution_priority == ResolutionPriority.P1


def test_route_dca_and_rebalance_5_25_with_proxy_and_cash_floor() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # Total NLV = $100,000; Cash = $2,000 (2% < 5% IPS floor -> $1,300 routes to SGOV first!)
    snap_low_cash = _make_portfolio_snapshot(
        holdings=[
            ("VOO", AssetType.ETF, Decimal("30000")),
            ("CGDV", AssetType.ETF, Decimal("10000")),
            ("NVDA", AssetType.EQUITY, Decimal("40000")),
            ("NASA", AssetType.ETF, Decimal("18000")),
        ],
        cash_amt=Decimal("2000"),
    )
    plan_low = route_monthly_dca(snap_low_cash, constitution)
    assert plan_low.cash_floor_priority_triggered is True
    assert plan_low.lines[0].symbol == "SGOV"
    assert plan_low.lines[0].allocated_usd == Decimal("1300.00")

    # Healthy cash = $10,000 (10%); CGDV counts toward SCHD (10% vs 15% target);
    # NVDA never gets DCA; total routed = $1,300.00 exactly
    snap_ok_cash = _make_portfolio_snapshot(
        holdings=[
            ("VOO", AssetType.ETF, Decimal("25000")),
            ("QQQM", AssetType.ETF, Decimal("15000")),
            ("CGDV", AssetType.ETF, Decimal("10000")),
            ("VXUS", AssetType.ETF, Decimal("1000")),
            ("NVDA", AssetType.EQUITY, Decimal("35000")),
            ("NASA", AssetType.ETF, Decimal("4000")),
        ],
        cash_amt=Decimal("10000"),
    )
    plan = route_monthly_dca(snap_ok_cash, constitution)
    assert plan.cash_floor_priority_triggered is False
    assert sum((ln.allocated_usd for ln in plan.lines), Decimal("0")) == Decimal("1300.00")
    routed_syms = {ln.symbol for ln in plan.lines}
    assert "NVDA" not in routed_syms
    assert "SATELLITE" not in routed_syms
    assert "NASA" not in routed_syms

    reb = check_rebalance_5_25(snap_ok_cash, constitution)
    assert reb.needs_rebalance is True
    assert reb.prohibited_holdings == {"NASA": Decimal("4.00")}
    by_sleeve = {s.sleeve: s for s in reb.sleeves}
    assert by_sleeve["SCHD"].proxy_breakdown == {"CGDV": Decimal("10.00")}
    assert by_sleeve["SATELLITE"].actual_pct == Decimal("35.00")


def test_cli_route_dca_check_rebalance_and_set_allocation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_copy = tmp_path / "constitution.yaml"
    cfg_copy.write_text(
        Path("config/investment_constitution.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    rc = cli_main(
        [
            "set-allocation",
            "--config",
            str(cfg_copy),
            "--preset",
            "aggressive_compounder_80_5_15",
            "--override",
            "VOO=40",
            "--override",
            "QQQM=15",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert '"VOO": "40"' in out

    rc2 = cli_main(
        ["route-dca", "--config", str(cfg_copy), "--source", "csv", "--offline", "--format", "json"]
    )
    assert rc2 == 0
    dca_out = capsys.readouterr().out
    assert '"total_amount_usd": "1300"' in dca_out

    rc3 = cli_main(
        ["check-rebalance", "--config", str(cfg_copy), "--source", "csv", "--format", "markdown"]
    )
    assert rc3 == 0
    reb_out = capsys.readouterr().out
    assert "Step A 策略执行与再平衡看板" in reb_out
