"""Unit & integration tests for PRD v1.3 §9 Valuation & Regime Diagnostics."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.cli import main as cli_main
from investment_agent.config.constitution import load_constitution
from investment_agent.data_sources.diagnostics_provider import (
    RawDiagnosticsInput,
    StaticDiagnosticsDataProvider,
    build_default_offline_provider,
)
from investment_agent.diagnostics import (
    DCAPacingAction,
    TechnicalRegime,
    ValuationRegime,
    format_diagnostics_markdown,
    run_diagnostics,
)
from investment_agent.diagnostics.indicators import (
    classify_2d_regime_and_dca,
    classify_technical_regime,
    classify_valuation_regime,
    compute_bollinger_pct_b,
    compute_drawdown_52w,
    compute_erp,
    compute_etf_dual_pe_with_outliers,
    compute_historical_pe_stats,
    compute_hv20_and_rank,
    compute_rsi,
    compute_sma_and_extension,
    weighted_harmonic_mean_pe,
)
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import PDIAction, ResolutionPriority
from investment_agent.portfolio.snapshot import build_portfolio_snapshot


def test_weighted_harmonic_mean_pe_handles_outliers_and_missing() -> None:
    # Equal weights 0.5, 0.5 with PEs 10 and 30 -> harmonic mean = 1 / (0.5/10 + 0.5/30) = 15.0
    pe, cov = weighted_harmonic_mean_pe([0.5, 0.5], [10.0, 30.0])
    assert pe == 15.0
    assert cov == 100.0

    # Constituent with negative/None PE excluded from denominator, coverage reflects valid weight
    pe2, cov2 = weighted_harmonic_mean_pe([0.6, 0.2, 0.2], [20.0, -5.0, None])
    assert pe2 == 20.0
    assert cov2 == 60.0


def test_historical_pe_stats_and_erp() -> None:
    stats = compute_historical_pe_stats(
        [15.0, 18.0, 20.0, 22.0, 25.0], current_pe=24.0, window_years=5
    )
    assert stats.median_pe == 20.0
    assert stats.mean_pe == 20.0
    assert stats.percentile == 80.0
    assert stats.band_minus_1sigma is not None and stats.band_plus_1sigma is not None
    assert stats.band_minus_1sigma < 20.0 < stats.band_plus_1sigma

    ey, erp = compute_erp(forward_pe=20.0, trailing_pe=25.0, treasury_10y_pct=4.25)
    assert ey == 5.0
    assert erp == 0.75


def test_technical_indicators_oversold_vs_overbought() -> None:
    # Steady downtrend -> low RSI, negative 200-DMA extension, negative drawdown
    down = [100.0 - i * 0.25 for i in range(260)]
    rsi_d = compute_rsi(down, 14)
    sma200, dist_pct, _ = compute_sma_and_extension(down, 200)
    bb = compute_bollinger_pct_b(down, 20)
    dd = compute_drawdown_52w(down, 252)

    assert rsi_d is not None and rsi_d < 30.0
    assert sma200 is not None and dist_pct is not None and dist_pct < -10.0
    assert bb is not None and bb < 0.2
    assert dd is not None and dd < -20.0

    # Steady uptrend -> high RSI
    up = [100.0 + i * 0.4 for i in range(260)]
    rsi_up = compute_rsi(up, 14)
    assert rsi_up is not None and rsi_up > 70.0


def test_2d_regime_matrix_and_dca_pacing() -> None:
    val_u = classify_valuation_regime(12.0, 15.0, erp_pct=2.0)
    assert val_u == ValuationRegime.UNDERVALUED

    tech_os = classify_technical_regime(26.0, 35.0, -1.8, -0.1, -14.0)
    assert tech_os == TechnicalRegime.OVERSOLD

    label, pacing, challenge = classify_2d_regime_and_dca(val_u, tech_os, vix=28.0)
    assert "黄金击球区" in label
    assert pacing == DCAPacingAction.ACCELERATE_DCA
    assert challenge is False

    val_o = classify_valuation_regime(88.0, 92.0, erp_pct=-0.2)
    assert val_o == ValuationRegime.OVERVALUED
    tech_ob = classify_technical_regime(76.0, 72.0, 2.3, 1.15, 0.0)
    assert tech_ob == TechnicalRegime.OVERBOUGHT

    label2, pacing2, challenge2 = classify_2d_regime_and_dca(val_o, tech_ob, vix=13.5)
    assert "过热警戒区" in label2
    assert pacing2 == DCAPacingAction.BASE_DCA_ONLY
    assert challenge2 is True


def test_run_diagnostics_default_watchlist_and_formatter() -> None:
    provider = build_default_offline_provider()
    report = run_diagnostics(
        portfolio_symbols=["SCHD", "MSFT"],
        provider=provider,
        as_of=datetime(2026, 11, 28, 14, 0, tzinfo=UTC),
    )
    assert report.watchlist == ["VOO", "QQQM", "SCHD", "VXUS", "SGOV", "MSFT"]
    assert len(report.diagnostics) == 6
    md = format_diagnostics_markdown(report)
    assert "VOO" in md
    assert "QQQM" in md
    assert "SCHD" in md
    assert "核心指标总览对比表" in md
    assert "逐标的深度拆解与数据口径" in md


def test_pdi_uses_dynamic_p3_and_respects_p1_override() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    provider = StaticDiagnosticsDataProvider(
        treasury_10y_pct=4.0,
        vix=26.0,
        inputs={
            "VOO": RawDiagnosticsInput(
                symbol="VOO",
                asset_class="ETF",
                current_price=Decimal("450"),
                daily_closes=[500.0 - i * 0.2 for i in range(260)],
                weekly_closes=[500.0 - i * 0.9 for i in range(60)],
                trailing_pe=17.0,
                forward_pe=16.0,
                historical_pe_5y=[18.0, 20.0, 22.0, 24.0, 26.0],
                historical_pe_10y=[17.0, 19.0, 21.0, 23.0, 25.0],
                data_sources=["static"],
            )
        },
    )
    as_of = datetime(2026, 11, 28, 14, 0, tzinfo=UTC)
    report = run_diagnostics(symbols=["VOO"], provider=provider, as_of=as_of)
    acct = Account(account_id="rh_tax", broker=Broker.ROBINHOOD, account_type=AccountType.TAXABLE)
    pos = [
        Position(
            account_id="rh_tax",
            broker=Broker.ROBINHOOD,
            symbol="VOO",
            asset_type=AssetType.ETF,
            quantity=Decimal("100"),
            average_cost=Decimal("400"),
            market_price=Decimal("450"),
            market_value=Decimal("45000"),
            as_of=as_of,
            source="test",
        )
    ]
    cash = [
        CashBalance(
            account_id="rh_tax",
            broker=Broker.ROBINHOOD,
            amount=Decimal("55000"),
            as_of=as_of,
            source="test",
        )
    ]
    prices = [
        MarketPrice(
            symbol="VOO",
            price_date=as_of.date(),
            close_price=Decimal("450"),
            source="test",
        )
    ]
    snapshot = build_portfolio_snapshot(
        accounts=[acct],
        positions=pos,
        cash_balances=cash,
        market_prices=prices,
        as_of=as_of,
    )

    result = evaluate_portfolio_decisions(snapshot, constitution, diagnostics=report)
    assert len(result.recommendations) == 1
    rec = result.recommendations[0]
    assert rec.action == PDIAction.STRONG_BUY
    assert rec.resolution_priority == ResolutionPriority.P3
    assert "Dynamic P3 Valuation" in rec.evidence[0]

    briefing = generate_daily_briefing(snapshot, result, constitution, diagnostics=report)
    assert "VOO" in briefing.text_body
    assert "估值透视与市场状态诊断看板" in briefing.text_body


def test_cli_diagnose_offline_json_and_markdown(capsys: pytest.CaptureFixture[str]) -> None:
    rc_md = cli_main(["diagnose", "--offline", "--format", "markdown"])
    assert rc_md == 0
    out_md = capsys.readouterr().out
    assert "VOO" in out_md and "QQQM" in out_md and "SCHD" in out_md

    rc_json = cli_main(["diagnose", "--offline", "--format", "json"])
    assert rc_json == 0
    out_json = capsys.readouterr().out
    assert '"watchlist"' in out_json
    assert '"VOO"' in out_json


def test_dual_pe_with_outliers_recommends_clean_on_cyclical_distortion() -> None:
    constituents = [
        ("AAPL", 0.08, 39.0, 34.0),
        ("MSFT", 0.07, 26.0, 20.0),
        ("MU", 0.05, 8.1, 3.16),
        ("TSLA", 0.03, 439.0, 185.0),
    ]
    res = compute_etf_dual_pe_with_outliers(constituents)
    assert res["recommended_version"] == "clean"
    assert res["raw_forward_pe"] < res["clean_forward_pe"]
    outliers = res["outliers"]
    assert len(outliers) == 2
    syms = {o.symbol for o in outliers}
    assert syms == {"MU", "TSLA"}


def test_hv20_and_rank_live_iv_and_proxy_fallback() -> None:
    closes = [100.0 * (1.0 + 0.005 * ((-1) ** i)) for i in range(260)]
    rank_live, note_live = compute_hv20_and_rank(closes, iv_pct=25.0)
    assert rank_live is not None and 0.0 <= rank_live <= 100.0
    assert "30DTE IV" in note_live

    rank_proxy, note_proxy = compute_hv20_and_rank(closes, iv_pct=0.0)
    assert rank_proxy is not None and 0.0 <= rank_proxy <= 100.0
    assert "HV20-Proxy" in note_proxy


def test_put_call_0dte_filter_and_freeze_enum_removed() -> None:
    from datetime import date

    from investment_agent.data_sources.diagnostics_provider import select_put_call_expiration

    today = date(2026, 12, 15)
    # Must skip 0DTE/1DTE/3DTE (<7 DTE) and prefer 21-45 DTE ("2027-01-15" = 31 DTE)
    chosen = select_put_call_expiration(
        ["2026-12-15", "2026-12-16", "2026-12-18", "2027-01-15", "2027-03-19"],
        today=today,
    )
    assert chosen == "2027-01-15"

    # If only <7 DTE contracts exist, return None rather than noisy 0DTE
    assert select_put_call_expiration(["2026-12-15", "2026-12-18"], today=today) is None

    # Dead FREEZE_CHECK_IPS path removed per PRD v1.4/v1.5
    assert "FREEZE_CHECK_IPS" not in DCAPacingAction.__members__


def test_nominal_erp_and_real_ecy_labels_are_explicit() -> None:
    provider = build_default_offline_provider()
    report = run_diagnostics(
        symbols=["VOO"],
        provider=provider,
        as_of=datetime(2026, 11, 28, 14, 0, tzinfo=UTC),
    )
    md = format_diagnostics_markdown(report)
    assert "名义 ERP (^TNX)" in md

