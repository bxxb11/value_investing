"""Deterministic financial & technical indicator calculations (PRD v1.3 §9)."""

from __future__ import annotations

import math
from statistics import mean, median, stdev

from investment_agent.diagnostics.models import (
    DCAPacingAction,
    HistoricalPEStats,
    OutlierCompany,
    TechnicalRegime,
    ValuationRegime,
)


def weighted_harmonic_mean_pe(
    weights: list[float],
    pes: list[float | None],
) -> tuple[float | None, float]:
    """Compute institutional Weighted Harmonic Mean P/E for an ETF or index.

    Formula: P/E_ETF = sum(w_i for valid) / sum(w_i / P/E_i for valid)
    Only constituents with positive weight and positive P/E (> 0) are included
    in the harmonic denominator; returns (harmonic_pe, coverage_pct).
    """
    if len(weights) != len(pes):
        raise ValueError("weights and pes must have equal length.")

    total_pos_weight = sum(w for w in weights if w > 0)
    if total_pos_weight <= 0:
        return None, 0.0

    valid_weight_sum = 0.0
    inv_pe_weighted_sum = 0.0
    for w, pe in zip(weights, pes, strict=True):
        if w > 0 and pe is not None and math.isfinite(pe) and pe > 0:
            valid_weight_sum += w
            inv_pe_weighted_sum += w / pe

    coverage_pct = round((valid_weight_sum / total_pos_weight) * 100.0, 2)
    if inv_pe_weighted_sum <= 0 or valid_weight_sum <= 0:
        return None, coverage_pct

    harmonic_pe = round(valid_weight_sum / inv_pe_weighted_sum, 2)
    return harmonic_pe, coverage_pct


def compute_etf_dual_pe_with_outliers(
    constituents: list[tuple[str, float, float | None, float | None]],
    *,
    min_pe: float = 5.0,
    max_pe: float = 100.0,
) -> dict[str, object]:
    """Compute Raw vs. Clean (outlier-excluded) ETF P/E and attribution.

    Each constituent tuple is (symbol, weight_fraction, trailing_pe, forward_pe).
    """
    total_w = sum(w for _, w, _, _ in constituents if w > 0) or 1.0
    weights = [w for _, w, _, _ in constituents]
    t_pes = [t for _, _, t, _ in constituents]
    f_pes = [f for _, _, _, f in constituents]

    raw_t, raw_t_cov = weighted_harmonic_mean_pe(weights, t_pes)
    raw_f, raw_f_cov = weighted_harmonic_mean_pe(weights, f_pes)

    def _is_valid(pe: float | None) -> bool:
        return pe is not None and math.isfinite(pe) and min_pe <= pe <= max_pe

    clean_t_pes = [t if _is_valid(t) else None for t in t_pes]
    clean_f_pes = [f if _is_valid(f) else None for f in f_pes]
    clean_t, _ = weighted_harmonic_mean_pe(weights, clean_t_pes)
    clean_f, _ = weighted_harmonic_mean_pe(weights, clean_f_pes)

    outliers: list[OutlierCompany] = []
    has_low_pe_distortion = False
    for sym, w, t, f in constituents:
        if w <= 0:
            continue
        w_pct = round((w / total_w) * 100.0, 2)
        reasons: list[str] = []
        if (t is not None and t <= 0) or (f is not None and f <= 0) or (t is None and f is None):
            reasons.append("负盈利或数据缺失")
        if (t is not None and 0 < t < min_pe) or (f is not None and 0 < f < min_pe):
            reasons.append(f"极低 P/E (<{min_pe:.0f}x，常见于周期股盈利峰值/口径异常)")
            has_low_pe_distortion = True
        if (t is not None and t > max_pe) or (f is not None and f > max_pe):
            reasons.append(f"极高 P/E (>{max_pe:.0f}x，高估值成长/微利股)")

        if reasons:
            impact_parts: list[str] = []
            if f is not None and 0 < f < min_pe and raw_f and clean_f:
                impact_parts.append(
                    f"调和平均对极低 P/E 极度敏感，单只拉低 Forward P/E 约 {clean_f - raw_f:.2f}x"
                )
            elif (f is not None and f > max_pe) or (t is not None and t > max_pe):
                impact_parts.append("高估值个股在调和平均分母中占比极小，对整体 P/E 抬升有限")
            else:
                impact_parts.append("缺失或负盈利不计入有效盈利分母")

            outliers.append(
                OutlierCompany(
                    symbol=sym,
                    weight_pct=w_pct,
                    trailing_pe=round(t, 2) if t is not None else None,
                    forward_pe=round(f, 2) if f is not None else None,
                    reason_category="；".join(reasons),
                    impact_note="；".join(impact_parts),
                )
            )

    fwd_diff_pct = (
        abs(clean_f - raw_f) / clean_f * 100.0
        if (raw_f is not None and clean_f is not None and clean_f > 0)
        else 0.0
    )
    ttm_diff_pct = (
        abs(clean_t - raw_t) / clean_t * 100.0
        if (raw_t is not None and clean_t is not None and clean_t > 0)
        else 0.0
    )

    if (fwd_diff_pct >= 15.0 or ttm_diff_pct >= 15.0) and has_low_pe_distortion:
        rec_ver = "clean"
        rec_reason = (
            f"完整版与剔除版偏差达 {max(fwd_diff_pct, ttm_diff_pct):.1f}%（≥15%），"
            "主要由极低 P/E 周期股/异常口径拉低所致，建议优先参考【剔除版】以反映常态估值中枢。"
        )
    elif outliers:
        rec_ver = "raw"
        rec_reason = (
            f"完整版与剔除版偏差较小（{max(fwd_diff_pct, ttm_diff_pct):.1f}% < 15%），"
            "异常成分对调和平均整体影响有限，建议参考【完整版】保留指数真实全貌。"
        )
    else:
        rec_ver = "raw"
        rec_reason = "前十大核心成分股均处于正常 P/E 区间（5x–100x），无需剔除异常值。"

    valid_f_sum = sum(
        w for _, w, _, f in constituents if w > 0 and f is not None and math.isfinite(f) and f > 0
    )
    valid_t_sum = sum(
        w for _, w, t, _ in constituents if w > 0 and t is not None and math.isfinite(t) and t > 0
    )
    ref_valid = valid_f_sum if raw_f is not None else valid_t_sum
    true_fund_cov = (
        round(min(100.0, ref_valid * 100.0), 2)
        if total_w <= 1.01
        else (raw_f_cov if raw_f is not None else raw_t_cov)
    )

    return {
        "raw_trailing_pe": raw_t,
        "raw_forward_pe": raw_f,
        "clean_trailing_pe": clean_t,
        "clean_forward_pe": clean_f,
        "coverage_pct": raw_f_cov if raw_f is not None else raw_t_cov,
        "true_fund_coverage_pct": true_fund_cov,
        "outliers": outliers,
        "recommended_version": rec_ver,
        "recommendation_reason": rec_reason,
    }


def compute_historical_pe_stats(
    history_pes: list[float],
    current_pe: float | None,
    window_years: int,
) -> HistoricalPEStats:
    """Compute historical P/E median, mean, std, +/-1s/2s bands, and percentile."""
    clean = [float(x) for x in history_pes if x is not None and math.isfinite(x) and 0 < x < 500]
    if not clean:
        return HistoricalPEStats(window_years=window_years, current_pe=current_pe)

    med = round(median(clean), 2)
    avg = round(mean(clean), 2)
    sd = round(stdev(clean), 2) if len(clean) >= 2 else 0.0

    pct: float | None = None
    z: float | None = None
    if current_pe is not None and math.isfinite(current_pe) and current_pe > 0:
        below_or_eq = sum(1 for x in clean if x <= current_pe)
        pct = round((below_or_eq / len(clean)) * 100.0, 1)
        if sd > 0:
            z = round((current_pe - avg) / sd, 2)

    return HistoricalPEStats(
        window_years=window_years,
        sample_count=len(clean),
        current_pe=round(current_pe, 2) if current_pe is not None else None,
        median_pe=med,
        mean_pe=avg,
        std_pe=sd,
        percentile=pct,
        band_minus_2sigma=round(max(0.0, avg - 2.0 * sd), 2),
        band_minus_1sigma=round(max(0.0, avg - sd), 2),
        band_plus_1sigma=round(avg + sd, 2),
        band_plus_2sigma=round(avg + 2.0 * sd, 2),
        z_score=z,
    )


def compute_erp(
    forward_pe: float | None,
    trailing_pe: float | None,
    treasury_10y_pct: float | None,
) -> tuple[float | None, float | None]:
    """Compute Earnings Yield (%) and Equity Risk Premium (ERP = E/P - 10Y Treasury)."""
    anchor_pe = (
        forward_pe
        if (forward_pe is not None and forward_pe > 0)
        else trailing_pe
        if (trailing_pe is not None and trailing_pe > 0)
        else None
    )
    if anchor_pe is None:
        return None, None
    ey = round(100.0 / anchor_pe, 2)
    if treasury_10y_pct is None:
        return ey, None
    return ey, round(ey - treasury_10y_pct, 2)


def compute_rsi(closes: list[float], period: int = 14) -> float | None:
    """Compute Wilder's smoothed RSI(14)."""
    if len(closes) < period + 1:
        return None

    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def compute_sma_and_extension(
    closes: list[float],
    window: int = 200,
    z_lookback: int = 252,
) -> tuple[float | None, float | None, float | None]:
    """Compute 200-DMA, % distance from 200-DMA, and 1Y rolling Z-score of that distance."""
    if len(closes) < window:
        return None, None, None

    extensions: list[float] = []
    # Compute rolling SMA(window) efficiently via prefix sums
    prefix = [0.0]
    for c in closes:
        prefix.append(prefix[-1] + c)

    for idx in range(window - 1, len(closes)):
        sma = (prefix[idx + 1] - prefix[idx + 1 - window]) / window
        if sma > 0:
            extensions.append(((closes[idx] - sma) / sma) * 100.0)

    if not extensions:
        return None, None, None

    latest_sma = round((prefix[-1] - prefix[-1 - window]) / window, 2)
    latest_ext = round(extensions[-1], 2)

    recent_exts = extensions[-z_lookback:]
    z_score: float | None = None
    if len(recent_exts) >= 20:
        sd = stdev(recent_exts)
        if sd > 0:
            z_score = round((extensions[-1] - mean(recent_exts)) / sd, 2)

    return latest_sma, latest_ext, z_score


def compute_bollinger_pct_b(
    closes: list[float],
    window: int = 20,
    num_std: float = 2.0,
) -> float | None:
    """Compute Bollinger %B = (Close - Lower) / (Upper - Lower)."""
    if len(closes) < window:
        return None
    slice_ = closes[-window:]
    mid = mean(slice_)
    sd = stdev(slice_) if len(slice_) >= 2 else 0.0
    if sd == 0:
        return 0.5
    upper = mid + num_std * sd
    lower = mid - num_std * sd
    width = upper - lower
    if width <= 0:
        return 0.5
    return round((closes[-1] - lower) / width, 3)


def compute_drawdown_52w(closes: list[float], window: int = 252) -> float | None:
    """Compute percentage drawdown from trailing 52-week high (<= 0)."""
    if not closes:
        return None
    recent = closes[-window:]
    peak = max(recent)
    if peak <= 0:
        return None
    return round(((closes[-1] / peak) - 1.0) * 100.0, 2)


def compute_hv20_and_rank(
    closes: list[float],
    *,
    iv_pct: float | None = None,
    hv_window: int = 20,
    lookback_days: int = 252,
) -> tuple[float | None, str]:
    """Compute 52W HV20 volatility rank using live 30DTE IV (>2%) or HV20-Proxy fallback."""
    if len(closes) < hv_window + 2:
        return None, ""

    rets: list[float] = []
    for i in range(1, len(closes)):
        if closes[i - 1] > 0 and closes[i] > 0:
            rets.append(math.log(closes[i] / closes[i - 1]))
    if len(rets) < hv_window:
        return None, ""

    hv_series = [
        stdev(rets[i - hv_window : i]) * math.sqrt(252.0) * 100.0
        for i in range(hv_window, len(rets) + 1)
    ]
    hv_1y = hv_series[-lookback_days:]
    if not hv_1y:
        return None, ""

    hv_min = min(hv_1y)
    hv_max = max(hv_1y)
    hv_curr = hv_1y[-1]
    span = hv_max - hv_min

    if iv_pct is not None and math.isfinite(iv_pct) and iv_pct > 2.0:
        rank = (
            50.0
            if span <= 0
            else round(max(0.0, min(100.0, (iv_pct - hv_min) / span * 100.0)), 1)
        )
        return rank, f"30DTE IV ({iv_pct:.1f}%) vs 52W HV20 [{hv_min:.1f}%–{hv_max:.1f}%]"

    rank = 50.0 if span <= 0 else round(max(0.0, min(100.0, (hv_curr - hv_min) / span * 100.0)), 1)
    return rank, f"HV20-Proxy ({hv_curr:.1f}%) vs 52W HV20 [{hv_min:.1f}%–{hv_max:.1f}%]"


def classify_valuation_regime(
    pe_5y_pct: float | None,
    pe_10y_pct: float | None,
    erp_pct: float | None = None,
    div_yield_5y_pct: float | None = None,
    undervalued_pe_pct: float = 20.0,
    overvalued_pe_pct: float = 80.0,
    overvalued_erp_floor_pct: float = -0.5,
) -> ValuationRegime:
    """Classify valuation regime from 5Y/10Y P/E percentiles (with ERP/div-yield sanity check)."""
    pcts = [p for p in (pe_5y_pct, pe_10y_pct) if p is not None]
    if not pcts:
        if div_yield_5y_pct is not None:
            if div_yield_5y_pct >= overvalued_pe_pct:
                return ValuationRegime.UNDERVALUED
            if div_yield_5y_pct <= undervalued_pe_pct:
                return ValuationRegime.OVERVALUED
            return ValuationRegime.FAIR
        return ValuationRegime.UNKNOWN

    avg_pct = mean(pcts)
    if avg_pct <= undervalued_pe_pct:
        return ValuationRegime.UNDERVALUED
    if avg_pct >= overvalued_pe_pct:
        return ValuationRegime.OVERVALUED
    if erp_pct is not None and erp_pct < overvalued_erp_floor_pct and avg_pct >= 70.0:
        return ValuationRegime.OVERVALUED
    return ValuationRegime.FAIR


def classify_technical_regime(
    rsi_daily: float | None,
    rsi_weekly: float | None,
    dist_200dma_z: float | None,
    bb_pct_b: float | None,
    drawdown_52w: float | None,
) -> TechnicalRegime:
    """Multi-timeframe technical resonance scoring (PRD v1.3 §9.3)."""
    score = 0

    if rsi_daily is not None:
        if rsi_daily < 30:
            score -= 2
        elif rsi_daily < 40:
            score -= 1
        elif rsi_daily > 70:
            score += 2
        elif rsi_daily > 62:
            score += 1

    if rsi_weekly is not None:
        if rsi_weekly < 40:
            score -= 2
        elif rsi_weekly < 45:
            score -= 1
        elif rsi_weekly > 70:
            score += 2
        elif rsi_weekly > 65:
            score += 1

    if dist_200dma_z is not None:
        if dist_200dma_z <= -1.5:
            score -= 2
        elif dist_200dma_z <= -0.8:
            score -= 1
        elif dist_200dma_z >= 2.0:
            score += 2
        elif dist_200dma_z >= 1.2:
            score += 1

    if bb_pct_b is not None:
        if bb_pct_b < 0.0:
            score -= 1
        elif bb_pct_b > 1.0:
            score += 1

    if drawdown_52w is not None and drawdown_52w <= -10.0:
        score -= 1

    if score <= -4:
        return TechnicalRegime.OVERSOLD
    if score <= -2:
        return TechnicalRegime.WEAK
    if score >= 4:
        return TechnicalRegime.OVERBOUGHT
    if score >= 2:
        return TechnicalRegime.STRONG
    return TechnicalRegime.NEUTRAL


def classify_2d_regime_and_dca(
    val_regime: ValuationRegime,
    tech_regime: TechnicalRegime,
    vix: float | None = None,
) -> tuple[str, DCAPacingAction, bool]:
    """Map 2D (Valuation x Technical) regime to label, DCA pacing, and Challenge flag."""
    is_oversold = tech_regime in (TechnicalRegime.OVERSOLD, TechnicalRegime.WEAK)
    is_overbought = tech_regime in (TechnicalRegime.OVERBOUGHT, TechnicalRegime.STRONG)
    panic_vix = vix is not None and vix >= 25.0

    if val_regime == ValuationRegime.UNDERVALUED:
        if tech_regime == TechnicalRegime.OVERSOLD or (is_oversold and panic_vix):
            return "低估 + 超卖 (黄金击球区)", DCAPacingAction.ACCELERATE_DCA, False
        if is_overbought:
            return "低估 + 偏热 (价值修复期)", DCAPacingAction.NORMAL_DCA, False
        return "低估 + 中性/偏弱", DCAPacingAction.ACCELERATE_DCA, False

    if val_regime == ValuationRegime.OVERVALUED:
        if tech_regime == TechnicalRegime.OVERBOUGHT:
            return "高估 + 超买 (过热警戒区)", DCAPacingAction.BASE_DCA_ONLY, True
        if is_oversold:
            return "高估 + 超卖 (估值消化期)", DCAPacingAction.NORMAL_DCA, False
        if is_overbought:
            return "高估 + 偏强 (谨慎追高)", DCAPacingAction.BASE_DCA_ONLY, True
        return "高估 + 中性", DCAPacingAction.BASE_DCA_ONLY, False

    if val_regime == ValuationRegime.FAIR:
        if tech_regime == TechnicalRegime.OVERSOLD:
            return "合理估值 + 超卖 (逢低配置区)", DCAPacingAction.ACCELERATE_DCA, False
        if tech_regime == TechnicalRegime.OVERBOUGHT:
            return "合理估值 + 超买 (防追高)", DCAPacingAction.BASE_DCA_ONLY, True
        return f"合理估值 + {tech_regime.value}", DCAPacingAction.NORMAL_DCA, False

    # ValuationRegime.UNKNOWN
    if tech_regime == TechnicalRegime.OVERBOUGHT:
        return "估值待确认 + 超买", DCAPacingAction.BASE_DCA_ONLY, True
    if tech_regime == TechnicalRegime.OVERSOLD:
        return "估值待确认 + 超卖", DCAPacingAction.NORMAL_DCA, False
    return f"估值待确认 + {tech_regime.value}", DCAPacingAction.NORMAL_DCA, False
