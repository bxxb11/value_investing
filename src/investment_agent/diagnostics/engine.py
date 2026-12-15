"""Deterministic diagnostics engine for PRD v1.3 §9."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from investment_agent.data_sources.diagnostics_provider import (
    DiagnosticsDataProvider,
    HybridDiagnosticsDataProvider,
)
from investment_agent.diagnostics.indicators import (
    classify_2d_regime_and_dca,
    classify_technical_regime,
    classify_valuation_regime,
    compute_bollinger_pct_b,
    compute_drawdown_52w,
    compute_erp,
    compute_historical_pe_stats,
    compute_rsi,
    compute_sma_and_extension,
)
from investment_agent.diagnostics.models import (
    ConfidenceLevel,
    DiagnosticsReport,
    TechnicalAndSentimentMetrics,
    TickerDiagnostic,
    ValuationMetrics,
)

DEFAULT_WATCHLIST: tuple[str, ...] = ("VOO", "QQQM", "SCHD", "VXUS", "SGOV")


def _resolve_watchlist(
    symbols: list[str] | None,
    portfolio_symbols: list[str] | None,
) -> list[str]:
    base = list(symbols) if symbols else list(DEFAULT_WATCHLIST)
    merged: list[str] = []
    seen: set[str] = set()
    for raw in [*base, *(portfolio_symbols or [])]:
        sym = raw.strip().upper()
        if sym and sym not in seen:
            seen.add(sym)
            merged.append(sym)
    return merged


def _macro_sentiment_note(vix: float | None, put_call: float | None) -> str:
    notes: list[str] = []
    if vix is not None:
        if vix >= 25.0:
            notes.append(f"VIX={vix} (恐慌升温)")
        elif vix <= 14.0:
            notes.append(f"VIX={vix} (市场自满)")
        else:
            notes.append(f"VIX={vix} (常态)")
    if put_call is not None:
        if put_call >= 1.1:
            notes.append(f"P/C={put_call} (避险偏高)")
        elif put_call <= 0.7:
            notes.append(f"P/C={put_call} (偏乐观)")
        else:
            notes.append(f"P/C={put_call} (中性)")
    return "; ".join(notes) if notes else "宏观情绪数据暂缺"


def _assess_confidence(
    *,
    has_prices: bool,
    has_forward_pe: bool,
    has_hist_pe: bool,
    etf_coverage_pct: float | None,
    true_fund_coverage_pct: float | None = None,
) -> ConfidenceLevel:
    if not has_prices:
        return ConfidenceLevel.LOW
    if true_fund_coverage_pct is not None and true_fund_coverage_pct < 30.0:
        return ConfidenceLevel.LOW
    if has_forward_pe and has_hist_pe:
        if etf_coverage_pct is not None and etf_coverage_pct < 50.0:
            return ConfidenceLevel.MEDIUM
        return ConfidenceLevel.HIGH
    if has_forward_pe or has_hist_pe:
        return ConfidenceLevel.MEDIUM
    return ConfidenceLevel.LOW


def run_diagnostics(
    symbols: list[str] | None = None,
    *,
    portfolio_symbols: list[str] | None = None,
    provider: DiagnosticsDataProvider | None = None,
    as_of: datetime | None = None,
    calibration: Any | None = None,
) -> DiagnosticsReport:
    """Run PRD v1.3 §9 valuation & multi-timeframe regime diagnostics."""
    now = as_of or datetime.now(UTC)
    active_provider = provider or HybridDiagnosticsDataProvider()
    watchlist = _resolve_watchlist(symbols, portfolio_symbols)

    treasury_10y, vix, put_call = active_provider.fetch_macro_context()
    macro_note = _macro_sentiment_note(vix, put_call)

    diagnostics: list[TickerDiagnostic] = []
    for sym in watchlist:
        raw = active_provider.fetch_ticker_input(sym)

        implied_growth: float | None = None
        if (
            raw.trailing_pe is not None
            and raw.forward_pe is not None
            and raw.trailing_pe > 0
            and raw.forward_pe > 0
        ):
            implied_growth = round(((raw.trailing_pe / raw.forward_pe) - 1.0) * 100.0, 2)

        ey_pct, erp_pct = compute_erp(raw.forward_pe, raw.trailing_pe, treasury_10y)

        pe_5y = (
            compute_historical_pe_stats(raw.historical_pe_5y, raw.trailing_pe, 5)
            if raw.historical_pe_5y
            else None
        )
        pe_10y = (
            compute_historical_pe_stats(raw.historical_pe_10y, raw.trailing_pe, 10)
            if raw.historical_pe_10y
            else None
        )

        val_regime = classify_valuation_regime(
            pe_5y.percentile if pe_5y else None,
            pe_10y.percentile if pe_10y else None,
            erp_pct=erp_pct,
            div_yield_5y_pct=raw.dividend_yield_5y_percentile,
            undervalued_pe_pct=(
                calibration.valuation_undervalued_pe_pct if calibration is not None else 20.0
            ),
            overvalued_pe_pct=(
                calibration.valuation_overvalued_pe_pct if calibration is not None else 80.0
            ),
            overvalued_erp_floor_pct=(
                calibration.valuation_overvalued_erp_floor_pct
                if calibration is not None
                else -0.5
            ),
        )

        valuation = ValuationMetrics(
            symbol=sym,
            asset_class=raw.asset_class,
            current_price=raw.current_price,
            trailing_pe=raw.trailing_pe,
            forward_pe=raw.forward_pe,
            raw_trailing_pe=raw.raw_trailing_pe,
            raw_forward_pe=raw.raw_forward_pe,
            clean_trailing_pe=raw.clean_trailing_pe,
            clean_forward_pe=raw.clean_forward_pe,
            recommended_pe_version=raw.recommended_pe_version,
            version_recommendation_reason=raw.version_recommendation_reason,
            excluded_outliers=raw.excluded_outliers,
            implied_growth_pct=implied_growth,
            earnings_yield_pct=ey_pct,
            treasury_10y_pct=treasury_10y,
            erp_pct=erp_pct,
            pe_5y=pe_5y,
            pe_10y=pe_10y,
            dividend_yield_pct=raw.dividend_yield_pct,
            dividend_yield_5y_percentile=raw.dividend_yield_5y_percentile,
            ev_to_ebitda=raw.ev_to_ebitda,
            price_to_fcf=raw.price_to_fcf,
            etf_coverage_pct=raw.etf_coverage_pct,
            true_fund_coverage_pct=raw.true_fund_coverage_pct,
            methodology=raw.methodology,
            valuation_regime=val_regime,
        )

        rsi_d = compute_rsi(raw.daily_closes, 14)
        rsi_w = compute_rsi(raw.weekly_closes, 14)
        sma_200, dist_200_pct, dist_200_z = compute_sma_and_extension(raw.daily_closes, 200)
        bb_pct_b = compute_bollinger_pct_b(raw.daily_closes, 20)
        dd_52w = compute_drawdown_52w(raw.daily_closes, 252)

        tech_regime = classify_technical_regime(rsi_d, rsi_w, dist_200_z, bb_pct_b, dd_52w)
        technicals = TechnicalAndSentimentMetrics(
            symbol=sym,
            rsi_daily_14=rsi_d,
            rsi_weekly_14=rsi_w,
            sma_200=sma_200,
            dist_200dma_pct=dist_200_pct,
            dist_200dma_zscore=dist_200_z,
            bollinger_pct_b=bb_pct_b,
            drawdown_52w_pct=dd_52w,
            vix=vix,
            put_call_ratio=put_call,
            iv_rank=raw.iv_rank,
            technical_regime=tech_regime,
            macro_sentiment_note=macro_note,
        )

        regime_label, dca_pacing, triggers_challenge = classify_2d_regime_and_dca(
            val_regime, tech_regime, vix=vix
        )

        confidence = _assess_confidence(
            has_prices=bool(raw.daily_closes),
            has_forward_pe=raw.forward_pe is not None,
            has_hist_pe=bool(raw.historical_pe_5y or raw.historical_pe_10y),
            etf_coverage_pct=raw.etf_coverage_pct,
            true_fund_coverage_pct=raw.true_fund_coverage_pct,
        )

        summary = (
            f"{sym} (${raw.current_price}): {regime_label} | "
            f"TTM P/E={raw.trailing_pe or 'N/A'}, Fwd P/E={raw.forward_pe or 'N/A'}, "
            f"名义 ERP (^TNX)={f'{erp_pct}%' if erp_pct is not None else 'N/A'} | "
            f"RSI(D/W)={rsi_d or 'N/A'}/{rsi_w or 'N/A'} → {dca_pacing.value}"
        )

        diagnostics.append(
            TickerDiagnostic(
                symbol=sym,
                as_of=now,
                valuation=valuation,
                technicals=technicals,
                regime_label=regime_label,
                dca_pacing=dca_pacing,
                triggers_pre_trade_challenge=triggers_challenge,
                data_sources=raw.data_sources,
                confidence=confidence,
                warnings=raw.warnings,
                summary=summary,
            )
        )

    return DiagnosticsReport(
        as_of=now,
        watchlist=watchlist,
        treasury_10y_pct=treasury_10y,
        vix=vix,
        put_call_ratio=put_call,
        diagnostics=diagnostics,
    )
