"""Low-complexity Layer 1 industry trend snapshot MVP (PRD v1.8)."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from statistics import median
from typing import Any

from investment_agent.research.models import (
    IndustryEtfMomentum,
    IndustryPeerMetric,
    IndustryPulseReport,
)

_Q2 = Decimal("0.01")


def _q2(val: Decimal | float | None) -> Decimal | None:
    if val is None:
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    return Decimal(str(val)).quantize(_Q2, rounding=ROUND_HALF_UP)


def _opt_pct(raw: Any, *, scale: float = 100.0) -> Decimal | None:
    if raw is None:
        return None
    try:
        val = float(raw) * scale
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return _q2(val)


def _opt_dec(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return _q2(val)


def _calc_return_pct(closes: list[float], lookback_days: int) -> Decimal | None:
    if len(closes) < 2:
        return None
    if len(closes) <= lookback_days:
        return None
    start = closes[-(lookback_days + 1)]
    end = closes[-1]
    if start <= 0:
        return None
    return _q2(((end / start) - 1.0) * 100.0)


def _calc_drawdown_52w(closes: list[float]) -> Decimal | None:
    window = closes[-252:] if len(closes) >= 252 else closes
    if not window:
        return None
    hi = max(window)
    end = window[-1]
    if hi <= 0:
        return None
    return _q2(((end / hi) - 1.0) * 100.0)


def _median_dec(values: list[Decimal | None]) -> Decimal | None:
    nums = [float(v) for v in values if v is not None]
    if not nums:
        return None
    return _q2(median(nums))


def _infer_eps_revision_trend(ticker_obj: Any) -> str:
    try:
        eps_trend = getattr(ticker_obj, "eps_trend", None)
        if eps_trend is None or getattr(eps_trend, "empty", True):
            return "UNKNOWN"
        row = eps_trend.iloc[0]
        cur = row.get("current") if hasattr(row, "get") else None
        ago30 = row.get("30daysAgo") if hasattr(row, "get") else None
        if cur is None or ago30 is None:
            return "UNKNOWN"
        cur_f = float(cur)
        ago_f = float(ago30)
        if not (math.isfinite(cur_f) and math.isfinite(ago_f)) or abs(ago_f) < 1e-6:
            return "UNKNOWN"
        chg = ((cur_f - ago_f) / abs(ago_f)) * 100.0
        if chg >= 1.5:
            return "UP"
        if chg <= -1.5:
            return "DOWN"
        return "FLAT"
    except Exception:
        return "UNKNOWN"


def fetch_yfinance_industry_inputs(
    etf_symbol: str,
    peer_tickers: list[str],
    *,
    benchmark_symbol: str = "VOO",
    as_of: date | None = None,
) -> dict[str, Any]:
    """Fetch free yfinance price histories & peer fundamentals for industry-pulse."""
    import yfinance as yf

    _ = as_of
    etf_sym = etf_symbol.strip().upper()
    bench_sym = benchmark_symbol.strip().upper()

    def _closes(sym: str) -> list[float]:
        hist = yf.Ticker(sym).history(period="18mo")
        if hist is None or hist.empty or "Close" not in hist.columns:
            return []
        return [float(x) for x in hist["Close"].dropna().tolist() if math.isfinite(float(x))]

    etf_closes = _closes(etf_sym)
    bench_closes = _closes(bench_sym)
    etf_info: dict[str, Any] = {}
    try:
        etf_info = dict(yf.Ticker(etf_sym).info or {})
    except Exception:
        etf_info = {}

    peers_raw: list[dict[str, Any]] = []
    for raw_t in peer_tickers:
        t = raw_t.strip().upper()
        if not t:
            continue
        try:
            tk = yf.Ticker(t)
            info = dict(tk.info or {})
            rev_trend = _infer_eps_revision_trend(tk)
        except Exception:
            info = {}
            rev_trend = "UNKNOWN"
        peers_raw.append({"ticker": t, "info": info, "eps_revision_trend": rev_trend})

    return {
        "etf_symbol": etf_sym,
        "benchmark_symbol": bench_sym,
        "etf_closes": etf_closes,
        "benchmark_closes": bench_closes,
        "etf_info": etf_info,
        "peers": peers_raw,
    }


def _extract_peer_metric(raw: dict[str, Any]) -> IndustryPeerMetric:
    ticker = str(raw.get("ticker") or "").strip().upper()
    info = raw.get("info") if isinstance(raw.get("info"), dict) else {}
    rev_raw = str(raw.get("eps_revision_trend") or "UNKNOWN").strip().upper()
    rev_trend = rev_raw if rev_raw in {"UP", "FLAT", "DOWN", "UNKNOWN"} else "UNKNOWN"

    mcap_raw = info.get("marketCap")
    mcap_b: Decimal | None = None
    if mcap_raw is not None:
        try:
            mc = float(mcap_raw) / 1e9
            if math.isfinite(mc) and mc > 0:
                mcap_b = _q2(mc)
        except (TypeError, ValueError):
            mcap_b = None

    fcf_margin = _opt_pct(raw.get("fcf_margin_pct"), scale=1.0)
    if fcf_margin is None:
        fcf = info.get("freeCashflow")
        rev = info.get("totalRevenue")
        try:
            if fcf is not None and rev is not None and float(rev) > 0:
                fcf_margin = _q2((float(fcf) / float(rev)) * 100.0)
        except (TypeError, ValueError):
            fcf_margin = None

    return IndustryPeerMetric(
        ticker=ticker,
        name=str(info.get("shortName") or info.get("longName") or ticker),
        current_price=_opt_dec(info.get("currentPrice") or info.get("regularMarketPrice")),
        market_cap_b=mcap_b,
        revenue_growth_yoy_pct=_opt_pct(info.get("revenueGrowth")),
        gross_margin_pct=_opt_pct(info.get("grossMargins")),
        operating_margin_pct=_opt_pct(info.get("operatingMargins")),
        roe_pct=_opt_pct(info.get("returnOnEquity")),
        fcf_margin_pct=fcf_margin,
        forward_pe=_opt_dec(info.get("forwardPE")),
        eps_revision_trend=rev_trend,  # type: ignore[arg-type]
    )


def _classify_pulse_and_regime(
    *,
    etf_mom: IndustryEtfMomentum,
    peers: list[IndustryPeerMetric],
    med_rev_growth: Decimal | None,
    med_fwd_pe: Decimal | None,
) -> tuple[str, str, str]:
    known_revs = [p.eps_revision_trend for p in peers if p.eps_revision_trend != "UNKNOWN"]
    if not known_revs:
        consensus = "UNKNOWN"
    else:
        up_cnt = sum(1 for r in known_revs if r == "UP")
        dn_cnt = sum(1 for r in known_revs if r == "DOWN")
        if up_cnt >= max(1, len(known_revs) * 0.6):
            consensus = "BROAD_UPGRADE"
        elif dn_cnt >= max(1, len(known_revs) * 0.6):
            consensus = "BROAD_DOWNGRADE"
        else:
            consensus = "MIXED_DIVERGENT"

    ex_6m = etf_mom.excess_6m_vs_bench_pct
    ex_1y = etf_mom.excess_1y_vs_bench_pct
    dd = etf_mom.drawdown_52w_pct
    rel_pos = (ex_6m is not None and ex_6m >= Decimal("0")) or (
        ex_1y is not None and ex_1y >= Decimal("0")
    )
    rel_neg = (ex_6m is not None and ex_6m <= Decimal("-5")) and (
        ex_1y is not None and ex_1y <= Decimal("-5")
    )

    if (
        med_fwd_pe is not None
        and med_fwd_pe >= Decimal("35")
        and ex_1y is not None
        and ex_1y >= Decimal("20")
    ):
        return (
            consensus,
            "PEAK_OVERHEATED",
            f"龙头中位 Forward P/E {med_fwd_pe} 偏高且 1Y 跑赢基准 +{ex_1y}%，警惕景气过热。",
        )
    if (med_rev_growth is not None and med_rev_growth < Decimal("0")) or (
        consensus == "BROAD_DOWNGRADE" and rel_neg
    ):
        return (
            consensus,
            "STRUCTURAL_HEADWIND",
            "龙头收入增速转负或 EPS 修正集体下修且明显跑输基准，需警惕行业逆风。",
        )
    if (
        consensus in {"BROAD_UPGRADE", "MIXED_DIVERGENT"}
        and dd is not None
        and dd <= Decimal("-15")
    ):
        return (
            consensus,
            "CYCLICAL_BOTTOMING",
            f"板块较 52W 高点回撤 {dd}%，但龙头预期出现企稳/上修迹象，呈现周期筑底特征。",
        )
    if (
        rel_pos
        and (med_rev_growth is None or med_rev_growth >= Decimal("5"))
        and consensus != "BROAD_DOWNGRADE"
    ):
        return (
            consensus,
            "STRUCTURAL_TAILWIND",
            "相对基准强弱为正、龙头中位收入增长健康且无集体下修，呈结构性顺风。",
        )
    return (
        consensus,
        "UNKNOWN",
        "量化指标分化或样本不足，建议结合 10-K/财报电话会人工定性判读。",
    )


def build_industry_pulse(
    etf_symbol: str,
    peer_tickers: list[str],
    *,
    benchmark_symbol: str = "VOO",
    as_of: date | None = None,
    data_fetcher: Callable[..., dict[str, Any]] | None = None,
) -> IndustryPulseReport:
    """Build deterministic low-complexity IndustryPulseReport (purely advisory)."""
    ref_date = as_of or date.today()
    fetcher = data_fetcher or fetch_yfinance_industry_inputs
    payload = fetcher(
        etf_symbol,
        peer_tickers,
        benchmark_symbol=benchmark_symbol,
        as_of=ref_date,
    )
    etf_sym = str(payload.get("etf_symbol") or etf_symbol).strip().upper()
    bench_sym = str(payload.get("benchmark_symbol") or benchmark_symbol).strip().upper()
    etf_closes: list[float] = list(payload.get("etf_closes") or [])
    bench_closes: list[float] = list(payload.get("benchmark_closes") or [])
    etf_info: dict[str, Any] = dict(payload.get("etf_info") or {})

    r3 = _calc_return_pct(etf_closes, 63)
    r6 = _calc_return_pct(etf_closes, 126)
    r1y = _calc_return_pct(etf_closes, 252)
    b3 = _calc_return_pct(bench_closes, 63)
    b6 = _calc_return_pct(bench_closes, 126)
    b1y = _calc_return_pct(bench_closes, 252)

    etf_mom = IndustryEtfMomentum(
        etf_symbol=etf_sym,
        benchmark_symbol=bench_sym,
        current_price=_q2(etf_closes[-1]) if etf_closes else None,
        return_3m_pct=r3,
        return_6m_pct=r6,
        return_1y_pct=r1y,
        excess_3m_vs_bench_pct=_q2(r3 - b3) if r3 is not None and b3 is not None else None,
        excess_6m_vs_bench_pct=_q2(r6 - b6) if r6 is not None and b6 is not None else None,
        excess_1y_vs_bench_pct=_q2(r1y - b1y) if r1y is not None and b1y is not None else None,
        drawdown_52w_pct=_calc_drawdown_52w(etf_closes),
        forward_pe=_opt_dec(etf_info.get("forwardPE")),
    )

    peers = [_extract_peer_metric(p) for p in (payload.get("peers") or [])]
    med_rev = _median_dec([p.revenue_growth_yoy_pct for p in peers])
    med_op = _median_dec([p.operating_margin_pct for p in peers])
    med_roe = _median_dec([p.roe_pct for p in peers])
    med_fcf = _median_dec([p.fcf_margin_pct for p in peers])
    med_pe = _median_dec([p.forward_pe for p in peers])

    consensus, regime, rationale = _classify_pulse_and_regime(
        etf_mom=etf_mom,
        peers=peers,
        med_rev_growth=med_rev,
        med_fwd_pe=med_pe,
    )

    warnings: list[str] = []
    if not etf_closes:
        warnings.append(f"未能拉取行业 ETF {etf_sym} 历史价格。")
    if not peers:
        warnings.append("未提供同行龙头标的（--peers），仅输出行业 ETF 动量。")

    return IndustryPulseReport(
        etf_symbol=etf_sym,
        benchmark_symbol=bench_sym,
        as_of=ref_date,
        etf_momentum=etf_mom,
        peers=peers,
        median_revenue_growth_pct=med_rev,
        median_operating_margin_pct=med_op,
        median_roe_pct=med_roe,
        median_fcf_margin_pct=med_fcf,
        median_forward_pe=med_pe,
        consensus_pulse=consensus,  # type: ignore[arg-type]
        suggested_trend_regime=regime,  # type: ignore[arg-type]
        trend_rationale=rationale,
        warnings=warnings,
    )


def format_industry_pulse_markdown(report: IndustryPulseReport) -> str:
    """Render concise 1-page industry trend scan Markdown for knowledge/industries/."""
    m = report.etf_momentum
    lines = [
        f"# 行业趋势速览 (industry-pulse) — {report.etf_symbol} ({report.as_of.isoformat()})",
        "",
        f"- **建议趋势标签（纯参考，不改写个股门禁）**：`{report.suggested_trend_regime}`",
        f"- **龙头 EPS 修正共振**：`{report.consensus_pulse}`",
        f"- **一句话解读**：{report.trend_rationale}",
        "",
        f"## 1. 宽行业 ETF ({m.etf_symbol}) vs {m.benchmark_symbol} 相对强弱",
        "| 周期 | ETF 涨跌 | 相对基准超额 | 52W 回撤 | ETF Forward P/E |",
        "| :--- | ---: | ---: | ---: | ---: |",
        f"| 3M | {m.return_3m_pct}% | {m.excess_3m_vs_bench_pct}% | "
        f"{m.drawdown_52w_pct}% | {m.forward_pe} |",
        f"| 6M | {m.return_6m_pct}% | {m.excess_6m_vs_bench_pct}% | — | — |",
        f"| 1Y | {m.return_1y_pct}% | {m.excess_1y_vs_bench_pct}% | — | — |",
        "",
        "## 2. 行业龙头利润池横向对比",
        "| 龙头 | 市值($B) | 营收增速 | 毛利率 | 营业利润率 | ROE | FCF 利润率 | "
        "Fwd P/E | EPS 修正 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for p in report.peers:
        lines.append(
            f"| {p.ticker} | {p.market_cap_b} | {p.revenue_growth_yoy_pct}% | "
            f"{p.gross_margin_pct}% | {p.operating_margin_pct}% | {p.roe_pct}% | "
            f"{p.fcf_margin_pct}% | {p.forward_pe} | {p.eps_revision_trend} |"
        )
    lines.extend(
        [
            "",
            f"**中位数参考**：营收增速 `{report.median_revenue_growth_pct}%` · "
            f"营业利润率 `{report.median_operating_margin_pct}%` · "
            f"ROE `{report.median_roe_pct}%` · "
            f"FCF 利润率 `{report.median_fcf_margin_pct}%` · "
            f"Fwd P/E `{report.median_forward_pe}`",
        ]
    )
    if report.warnings:
        lines.append("")
        for w in report.warnings:
            lines.append(f"> ⚠️ {w}")
    return "\n".join(lines) + "\n"
