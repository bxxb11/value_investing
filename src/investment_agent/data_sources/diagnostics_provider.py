"""Hybrid & static data providers for PRD v1.3 §9 Valuation & Regime Diagnostics."""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import httpx

from investment_agent.diagnostics.models import OutlierCompany


@dataclass
class RawDiagnosticsInput:
    """Raw market, valuation, and options data for a single ticker."""

    symbol: str
    asset_class: str = "ETF"
    current_price: Decimal = Decimal("0")
    daily_closes: list[float] = field(default_factory=list)
    weekly_closes: list[float] = field(default_factory=list)
    trailing_pe: float | None = None
    forward_pe: float | None = None
    raw_trailing_pe: float | None = None
    raw_forward_pe: float | None = None
    clean_trailing_pe: float | None = None
    clean_forward_pe: float | None = None
    recommended_pe_version: str = "raw"
    version_recommendation_reason: str = ""
    excluded_outliers: list[OutlierCompany] = field(default_factory=list)
    historical_pe_5y: list[float] = field(default_factory=list)
    historical_pe_10y: list[float] = field(default_factory=list)
    dividend_yield_pct: float | None = None
    dividend_yield_5y_percentile: float | None = None
    ev_to_ebitda: float | None = None
    price_to_fcf: float | None = None
    etf_coverage_pct: float | None = None
    true_fund_coverage_pct: float | None = None
    methodology: str = ""
    iv_rank: float | None = None
    data_sources: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def normalize_yfinance_symbol(symbol: str) -> str:
    """Convert US share-class dots (.A/.B, e.g. BRK.B -> BRK-B) while preserving intl suffixes."""
    sym = symbol.strip().upper()
    return re.sub(r"\.([AB])$", r"-\1", sym)


class DiagnosticsDataProvider(Protocol):
    """Protocol for fetching macro context and per-ticker valuation/technical inputs."""

    def fetch_macro_context(self) -> tuple[float | None, float | None, float | None]:
        """Return (treasury_10y_pct, vix, put_call_ratio)."""
        ...

    def fetch_ticker_input(self, symbol: str) -> RawDiagnosticsInput:
        """Return raw valuation & price series for a single symbol."""
        ...


class StaticDiagnosticsDataProvider:
    """Deterministic offline provider for unit tests and offline demonstrations."""

    def __init__(
        self,
        *,
        treasury_10y_pct: float | None = 4.25,
        vix: float | None = 16.5,
        put_call_ratio: float | None = 0.88,
        inputs: dict[str, RawDiagnosticsInput] | None = None,
    ) -> None:
        self._treasury_10y_pct = treasury_10y_pct
        self._vix = vix
        self._put_call_ratio = put_call_ratio
        self._inputs = {k.upper(): v for k, v in (inputs or {}).items()}

    def fetch_macro_context(self) -> tuple[float | None, float | None, float | None]:
        return self._treasury_10y_pct, self._vix, self._put_call_ratio

    def fetch_ticker_input(self, symbol: str) -> RawDiagnosticsInput:
        sym = symbol.strip().upper()
        if sym in self._inputs:
            return self._inputs[sym]
        return RawDiagnosticsInput(
            symbol=sym,
            warnings=[f"No static diagnostics data configured for {sym}."],
        )


def _generate_sample_series(base: float, n: int, drift: float = 0.0002) -> list[float]:
    """Generate a deterministic price series for offline fallback demos."""
    vals = [base]
    for i in range(1, n):
        wave = 0.012 * ((i % 17) - 8) / 8.0
        vals.append(round(vals[-1] * (1.0 + drift + wave), 2))
    return vals


def build_default_offline_provider() -> StaticDiagnosticsDataProvider:
    """Create a realistic offline sample provider for VOO, QQQM, and SCHD."""
    voo_closes = _generate_sample_series(410.0, 260, drift=0.0009)
    qqqm_closes = _generate_sample_series(165.0, 260, drift=0.0012)
    schd_closes = _generate_sample_series(74.0, 260, drift=0.0003)
    # Nudge SCHD slightly below peak to demonstrate realistic differentiation
    schd_closes[-1] = round(max(schd_closes) * 0.92, 2)

    return StaticDiagnosticsDataProvider(
        treasury_10y_pct=4.25,
        vix=17.4,
        put_call_ratio=0.91,
        inputs={
            "VOO": RawDiagnosticsInput(
                symbol="VOO",
                asset_class="ETF",
                current_price=Decimal(str(voo_closes[-1])),
                daily_closes=voo_closes,
                weekly_closes=voo_closes[::5],
                trailing_pe=26.4,
                forward_pe=22.1,
                historical_pe_5y=[19.5, 21.0, 22.4, 23.8, 24.5, 25.1, 27.2],
                historical_pe_10y=[17.2, 18.5, 19.5, 20.8, 22.0, 23.5, 25.1, 27.2],
                dividend_yield_pct=1.28,
                etf_coverage_pct=86.5,
                methodology="Static demo (Weighted Harmonic Mean of S&P 500 constituents)",
                iv_rank=28.0,
                data_sources=["static_demo"],
            ),
            "QQQM": RawDiagnosticsInput(
                symbol="QQQM",
                asset_class="ETF",
                current_price=Decimal(str(qqqm_closes[-1])),
                daily_closes=qqqm_closes,
                weekly_closes=qqqm_closes[::5],
                trailing_pe=33.8,
                forward_pe=27.5,
                historical_pe_5y=[24.0, 26.5, 28.0, 30.2, 31.8, 34.5],
                historical_pe_10y=[21.0, 23.0, 25.0, 27.5, 29.0, 31.8, 34.5],
                dividend_yield_pct=0.58,
                etf_coverage_pct=91.2,
                methodology="Static demo (Weighted Harmonic Mean of Nasdaq-100 constituents)",
                iv_rank=34.0,
                data_sources=["static_demo"],
            ),
            "SCHD": RawDiagnosticsInput(
                symbol="SCHD",
                asset_class="ETF",
                current_price=Decimal(str(schd_closes[-1])),
                daily_closes=schd_closes,
                weekly_closes=schd_closes[::5],
                trailing_pe=16.2,
                forward_pe=14.8,
                historical_pe_5y=[14.5, 15.8, 16.5, 17.4, 18.2, 19.1],
                historical_pe_10y=[14.0, 15.2, 16.0, 16.8, 17.5, 18.4, 19.1],
                dividend_yield_pct=3.65,
                dividend_yield_5y_percentile=78.0,
                etf_coverage_pct=88.0,
                methodology="Static demo (Weighted Harmonic Mean + Dividend Yield 5Y)",
                iv_rank=22.0,
                data_sources=["static_demo"],
            ),
        },
    )


def select_put_call_expiration(
    expirations: list[str] | tuple[str, ...],
    *,
    today: date | None = None,
    min_dte: int = 7,
    preferred_min_dte: int = 21,
    preferred_max_dte: int = 45,
) -> str | None:
    """Select an option expiration excluding <7 DTE 0DTE/1DTE noise, preferring 21-45 DTE."""
    ref = today or date.today()
    eligible: list[tuple[int, str]] = []
    for raw in expirations:
        try:
            exp_dt = date.fromisoformat(str(raw).strip()[:10])
        except ValueError:
            continue
        dte = (exp_dt - ref).days
        if dte >= min_dte:
            eligible.append((dte, str(raw)))

    if not eligible:
        return None

    def _rank(item: tuple[int, str]) -> tuple[int, int, int]:
        dte = item[0]
        if preferred_min_dte <= dte <= preferred_max_dte:
            band_dist = 0
        elif dte < preferred_min_dte:
            band_dist = preferred_min_dte - dte
        else:
            band_dist = dte - preferred_max_dte
        return (band_dist, abs(dte - 30), dte)

    return min(eligible, key=_rank)[1]


class HybridDiagnosticsDataProvider:
    """Live hybrid provider: optional FMP/AlphaVantage + yfinance + SEC EDGAR."""

    def __init__(self, fmp_api_key: str | None = None, timeout: float = 8.0) -> None:
        self._fmp_api_key = fmp_api_key or os.environ.get("FMP_API_KEY")
        self._timeout = timeout

    def fetch_macro_context(self) -> tuple[float | None, float | None, float | None]:
        import yfinance as yf

        treasury_10y: float | None = None
        vix: float | None = None
        put_call: float | None = None

        try:
            tnx = yf.Ticker("^TNX").history(period="5d")
            if tnx is not None and not tnx.empty and "Close" in tnx:
                tnx_closes = tnx["Close"].dropna()
                if not tnx_closes.empty:
                    val = float(tnx_closes.iloc[-1])
                    if math.isfinite(val):
                        # ^TNX is quoted in % * 1 or % directly depending on feed (usually ~4.25)
                        treasury_10y = round(val / 10.0 if val > 20.0 else val, 2)
        except Exception:
            pass

        try:
            vix_hist = yf.Ticker("^VIX").history(period="5d")
            if vix_hist is not None and not vix_hist.empty and "Close" in vix_hist:
                vix_closes = vix_hist["Close"].dropna()
                if not vix_closes.empty:
                    vix_val = float(vix_closes.iloc[-1])
                    if math.isfinite(vix_val):
                        vix = round(vix_val, 2)
        except Exception:
            pass

        # Approximate market Put/Call ratio from SPY options volume (exclude <7 DTE noise)
        try:
            spy = yf.Ticker("SPY")
            exps = spy.options
            target_exp = select_put_call_expiration(list(exps)) if exps else None
            if target_exp is not None:
                chain = spy.option_chain(target_exp)
                put_vol = float(chain.puts["volume"].fillna(0).sum())
                call_vol = float(chain.calls["volume"].fillna(0).sum())
                if call_vol > 0:
                    put_call = round(put_vol / call_vol, 2)
        except Exception:
            pass

        return treasury_10y, vix, put_call

    def _load_fmp_cache(self) -> dict[str, dict[str, object]]:
        cache_path = Path("data/imports/fmp_ratios_cache.json")
        if not cache_path.is_file():
            return {}
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_fmp_cache(self, cache: dict[str, dict[str, object]]) -> None:
        cache_path = Path("data/imports/fmp_ratios_cache.json")
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _fetch_fmp_historical_pe(self, symbol: str) -> list[float]:
        """Fetch up to 5Y annual P/E ratios via FMP /stable/ratios with daily cache."""
        if not self._fmp_api_key:
            return []
        today_key = date.today().isoformat()
        cache_key = f"{symbol.upper()}:{today_key}"
        cache = self._load_fmp_cache()
        if cache_key in cache:
            cached = cache[cache_key].get("pes", [])
            return [float(x) for x in cached if isinstance(x, int | float)]

        url = "https://financialmodelingprep.com/stable/ratios"
        try:
            resp = httpx.get(
                url,
                params={"symbol": symbol.upper(), "limit": 5, "apikey": self._fmp_api_key},
                timeout=self._timeout,
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
            if not isinstance(data, list):
                return []
            pes: list[float] = []
            for row in data:
                pe = row.get("priceToEarningsRatio") or row.get("priceEarningsRatio")
                if isinstance(pe, int | float) and 0 < pe < 500:
                    pes.append(round(float(pe), 2))
            cache[cache_key] = {"pes": pes}
            self._save_fmp_cache(cache)
            return pes
        except Exception:
            return []

    def _collect_etf_constituents(
        self,
        ticker_obj: object,
    ) -> list[tuple[str, float, float | None, float | None]]:
        """Collect (symbol, weight, trailing_pe, forward_pe) for ETF top holdings."""
        import yfinance as yf

        try:
            funds = getattr(ticker_obj, "funds_data", None)
            if funds is None:
                return []
            holdings = getattr(funds, "top_holdings", None)
            if holdings is None or holdings.empty:
                return []
        except Exception:
            return []

        constituents: list[tuple[str, float, float | None, float | None]] = []
        for sym_idx, row in holdings.head(15).iterrows():
            holding_sym = normalize_yfinance_symbol(str(sym_idx))
            w_raw = row.get("Holding Percent") or row.get("holdingPercent") or 0.0
            try:
                w = float(w_raw)
            except (TypeError, ValueError):
                continue
            if w <= 0:
                continue
            try:
                h_info = yf.Ticker(holding_sym).info or {}
                t_pe = h_info.get("trailingPE")
                f_pe = h_info.get("forwardPE")
                constituents.append(
                    (
                        holding_sym,
                        w,
                        float(t_pe) if isinstance(t_pe, int | float) else None,
                        float(f_pe) if isinstance(f_pe, int | float) else None,
                    )
                )
            except Exception:
                constituents.append((holding_sym, w, None, None))
        return constituents

    def _compute_5y_dividend_yield_percentile(
        self,
        ticker_obj: object,
        current_div_pct: float | None,
    ) -> float | None:
        """Compute rolling 12M dividend yield 5Y percentile from yfinance history."""
        if current_div_pct is None or current_div_pct <= 0:
            return None
        try:
            divs = getattr(ticker_obj, "dividends", None)
            hist_5y = ticker_obj.history(period="5y", interval="1d")  # type: ignore[attr-defined]
            if divs is None or divs.empty or hist_5y is None or hist_5y.empty:
                return None
            closes = hist_5y["Close"].dropna()
            if closes.empty:
                return None
            # Align dividend series index timezone with closes if needed
            divs_s = divs.sort_index()
            if getattr(divs_s.index, "tz", None) is not None:
                divs_s = divs_s.tz_localize(None)
            closes_s = closes.sort_index()
            if getattr(closes_s.index, "tz", None) is not None:
                closes_s = closes_s.tz_localize(None)
            from datetime import timedelta

            monthly_closes = closes_s.resample("ME").last().dropna()
            yields_5y: list[float] = []
            for dt, px in monthly_closes.items():
                if px <= 0:
                    continue
                window_start = dt - timedelta(days=365)
                mask = (divs_s.index > window_start) & (divs_s.index <= dt)
                ttm_div = float(divs_s.loc[mask].sum())
                if ttm_div > 0:
                    yields_5y.append((ttm_div / float(px)) * 100.0)
            if len(yields_5y) < 12:
                return None
            below_or_eq = sum(1 for y in yields_5y if y <= current_div_pct)
            return round((below_or_eq / len(yields_5y)) * 100.0, 1)
        except Exception:
            return None

    def _synthesize_etf_5y_historical_pe(
        self,
        constituents: list[tuple[str, float, float | None, float | None]],
    ) -> list[float]:
        """Synthesize ETF 5Y historical P/E via Weighted Harmonic Mean of top holdings."""
        from investment_agent.diagnostics.indicators import weighted_harmonic_mean_pe

        if not self._fmp_api_key or not constituents:
            return []
        top = constituents[:10]
        per_year_weights: list[list[float]] = [[] for _ in range(5)]
        per_year_pes: list[list[float | None]] = [[] for _ in range(5)]

        for sym, w, _, _ in top:
            pes = self._fetch_fmp_historical_pe(sym)
            if not pes:
                continue
            for yr_idx in range(min(5, len(pes))):
                per_year_weights[yr_idx].append(w)
                per_year_pes[yr_idx].append(pes[yr_idx])

        synthesized: list[float] = []
        for yr_idx in range(5):
            if per_year_weights[yr_idx]:
                h_pe, _ = weighted_harmonic_mean_pe(
                    per_year_weights[yr_idx], per_year_pes[yr_idx]
                )
                if h_pe is not None:
                    synthesized.append(h_pe)
        return synthesized

    def fetch_ticker_input(self, symbol: str) -> RawDiagnosticsInput:
        import yfinance as yf

        from investment_agent.diagnostics.indicators import compute_etf_dual_pe_with_outliers

        sym = symbol.strip().upper()
        yf_sym = normalize_yfinance_symbol(sym)
        sources: list[str] = ["yfinance"]
        warnings: list[str] = []

        ticker = yf.Ticker(yf_sym)
        daily_closes: list[float] = []
        weekly_closes: list[float] = []
        current_price = Decimal("0")

        try:
            hist_d = ticker.history(period="2y", interval="1d")
            if hist_d is not None and not hist_d.empty:
                daily_closes = [round(float(x), 4) for x in hist_d["Close"].dropna().tolist()]
                if daily_closes:
                    current_price = Decimal(str(round(daily_closes[-1], 2)))
        except Exception as exc:
            warnings.append(f"Daily price fetch failed: {exc}")

        try:
            hist_w = ticker.history(period="5y", interval="1wk")
            if hist_w is not None and not hist_w.empty:
                weekly_closes = [round(float(x), 4) for x in hist_w["Close"].dropna().tolist()]
        except Exception:
            if daily_closes:
                weekly_closes = daily_closes[::5]

        info: dict[str, object] = {}
        try:
            info = ticker.info or {}
        except Exception:
            warnings.append("Ticker metadata unavailable from yfinance.")

        quote_type = str(info.get("quoteType", "")).upper()
        asset_class = "ETF" if quote_type == "ETF" else "EQUITY"

        trailing_pe = info.get("trailingPE")
        forward_pe = info.get("forwardPE")
        t_pe = float(trailing_pe) if isinstance(trailing_pe, int | float) else None
        f_pe = float(forward_pe) if isinstance(forward_pe, int | float) else None

        div_raw = info.get("dividendYield") or info.get("yield")
        div_pct: float | None = None
        if isinstance(div_raw, int | float):
            div_pct = round(float(div_raw) * 100.0 if div_raw < 0.25 else float(div_raw), 2)

        ev_ebitda = info.get("enterpriseToEbitda")
        ev_ebitda_val = float(ev_ebitda) if isinstance(ev_ebitda, int | float) else None

        p_fcf: float | None = None
        fcf = info.get("freeCashflow")
        mcap = info.get("marketCap")
        if isinstance(fcf, int | float) and isinstance(mcap, int | float) and fcf > 0:
            p_fcf = round(float(mcap) / float(fcf), 2)

        raw_t_pe: float | None = t_pe
        raw_f_pe: float | None = f_pe
        clean_t_pe: float | None = None
        clean_f_pe: float | None = None
        rec_ver = "raw"
        rec_reason = ""
        excluded_outliers: list[OutlierCompany] = []
        etf_cov: float | None = None
        true_fund_cov: float | None = None
        methodology = "Direct yfinance multiples"
        constituents: list[tuple[str, float, float | None, float | None]] = []

        if asset_class == "ETF":
            constituents = self._collect_etf_constituents(ticker)
            if constituents:
                dual = compute_etf_dual_pe_with_outliers(constituents)
                raw_t_pe = dual["raw_trailing_pe"]  # type: ignore[assignment]
                raw_f_pe = dual["raw_forward_pe"]  # type: ignore[assignment]
                clean_t_pe = dual["clean_trailing_pe"]  # type: ignore[assignment]
                clean_f_pe = dual["clean_forward_pe"]  # type: ignore[assignment]
                etf_cov = dual["coverage_pct"]  # type: ignore[assignment]
                true_fund_cov = dual["true_fund_coverage_pct"]  # type: ignore[assignment]
                excluded_outliers = dual["outliers"]  # type: ignore[assignment]
                rec_ver = str(dual["recommended_version"])
                rec_reason = str(dual["recommendation_reason"])

                if rec_ver == "clean" and (clean_f_pe is not None or clean_t_pe is not None):
                    t_pe = clean_t_pe if clean_t_pe is not None else raw_t_pe
                    f_pe = clean_f_pe if clean_f_pe is not None else raw_f_pe
                else:
                    t_pe = raw_t_pe if raw_t_pe is not None else t_pe
                    f_pe = raw_f_pe if raw_f_pe is not None else f_pe

                methodology = (
                    f"Weighted Harmonic Mean (Top-N valid {etf_cov}% | "
                    f"Fund AUM coverage {true_fund_cov}%); "
                    "5Y历史P/E采用当前前10大成分股权重回溯合成"
                )
                if true_fund_cov is not None and true_fund_cov < 30.0:
                    warnings.append(
                        f"ETF 成分股真实基金资产覆盖率仅 {true_fund_cov}% (<30%)，"
                        "P/E 置信度降级为 Low。"
                    )
            elif t_pe is not None:
                methodology = "yfinance ETF trailingPE (Forward PE unavailable)"
                warnings.append("ETF Forward P/E unavailable; ERP uses Trailing P/E fallback.")

        div_5y_pct: float | None = None
        if asset_class == "ETF" and div_pct is not None and div_pct > 0:
            div_5y_pct = self._compute_5y_dividend_yield_percentile(ticker, div_pct)

        hist_pe_5y: list[float] = []
        hist_pe_10y: list[float] = []
        if asset_class == "ETF":
            hist_pe_5y = self._synthesize_etf_5y_historical_pe(constituents)
            if hist_pe_5y:
                sources.append("FMP (5Y Holdings Synthesis)")
                warnings.append(
                    "历史5Y P/E口径局限：受限于免费API无历史ETF持仓权重且Constitution禁止未授权网页"
                    "抓取，当前采用“最新前10大成分股+当前权重”回溯合成过去5年P/E，存在权重漂移与幸存者"
                    "偏差（如高成长/周期股当前权重高于历史），且10Y序列受限于FMP免费版窗口按PRD降级为N/A。"
                )
            else:
                warnings.append("ETF 5Y/10Y 历史 P/E 序列暂不可用，分位按 PRD 降级为 N/A。")
        else:
            hist_pe_5y = self._fetch_fmp_historical_pe(sym)
            if hist_pe_5y:
                sources.append("FMP")
                warnings.append("10Y P/E 序列受限于 FMP 免费版 5Y 窗口，按 PRD 降级为 N/A。")
            else:
                warnings.append(
                    "Historical 5Y/10Y P/E series requires FMP_API_KEY; percentile marked N/A."
                )

        # Compute 52W HV20-based IV Rank (30DTE ATM IV when >2%, else HV20-Proxy)
        from investment_agent.diagnostics.indicators import compute_hv20_and_rank

        iv_pct: float | None = None
        try:
            exps = ticker.options
            if exps and daily_closes:
                today_d = date.today()
                valid_exps = [
                    (abs((date.fromisoformat(e) - today_d).days - 30), e)
                    for e in exps
                    if (date.fromisoformat(e) - today_d).days >= 14
                ]
                target_exp = min(valid_exps)[1] if valid_exps else exps[0]
                calls = ticker.option_chain(target_exp).calls
                if not calls.empty and "impliedVolatility" in calls:
                    spot = daily_closes[-1]
                    atm_calls = calls[
                        (calls["strike"] >= spot * 0.95) & (calls["strike"] <= spot * 1.05)
                    ]
                    target_calls = atm_calls if not atm_calls.empty else calls
                    iv_series = target_calls["impliedVolatility"].dropna()
                    if not iv_series.empty:
                        iv_pct = float(iv_series.median()) * 100.0
        except Exception:
            pass

        iv_rank, iv_note = compute_hv20_and_rank(daily_closes, iv_pct=iv_pct)
        if iv_note.startswith("HV20-Proxy"):
            warnings.append(f"期权链 IV 盘外归零或缺失，IV Rank 自动降级为 {iv_note}。")

        return RawDiagnosticsInput(
            symbol=sym,
            asset_class=asset_class,
            current_price=current_price,
            daily_closes=daily_closes,
            weekly_closes=weekly_closes,
            trailing_pe=t_pe,
            forward_pe=f_pe,
            raw_trailing_pe=raw_t_pe,
            raw_forward_pe=raw_f_pe,
            clean_trailing_pe=clean_t_pe,
            clean_forward_pe=clean_f_pe,
            recommended_pe_version=rec_ver,
            version_recommendation_reason=rec_reason,
            excluded_outliers=excluded_outliers,
            historical_pe_5y=hist_pe_5y,
            historical_pe_10y=hist_pe_10y,
            dividend_yield_pct=div_pct,
            dividend_yield_5y_percentile=div_5y_pct,
            ev_to_ebitda=ev_ebitda_val,
            price_to_fcf=p_fcf,
            etf_coverage_pct=etf_cov,
            true_fund_coverage_pct=true_fund_cov,
            methodology=methodology,
            iv_rank=iv_rank,
            data_sources=sources,
            warnings=warnings,
        )
