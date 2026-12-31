"""Market price and sector providers (yfinance + static offline test provider)."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Protocol

from investment_agent.models.domain import MarketPrice


class MarketDataProvider(Protocol):
    """Protocol for fetching daily closing prices and sector classifications."""

    def fetch_latest_prices(self, symbols: list[str]) -> list[MarketPrice]: ...

    def fetch_sectors(self, symbols: list[str]) -> dict[str, str]: ...


class StaticMarketDataProvider:
    """Deterministic in-memory market data provider for tests and offline demos."""

    def __init__(
        self,
        prices: list[MarketPrice] | None = None,
        sectors: dict[str, str] | None = None,
    ) -> None:
        self._prices = prices or []
        self._sectors = {k.upper(): v for k, v in (sectors or {}).items()}

    def fetch_latest_prices(self, symbols: list[str]) -> list[MarketPrice]:
        requested = {s.upper() for s in symbols}
        return [p for p in self._prices if p.symbol.upper() in requested]

    def fetch_sectors(self, symbols: list[str]) -> dict[str, str]:
        return {s.upper(): self._sectors[s.upper()] for s in symbols if s.upper() in self._sectors}


class YFinanceMarketDataProvider:
    """Live daily close and sector fetcher powered by ``yfinance``."""

    def fetch_latest_prices(self, symbols: list[str]) -> list[MarketPrice]:
        import yfinance as yf

        results: list[MarketPrice] = []
        for raw_symbol in symbols:
            symbol = raw_symbol.strip().upper()
            yf_symbol = symbol.replace(".", "-")
            try:
                hist = yf.Ticker(yf_symbol).history(period="5d")
            except Exception:
                continue
            if hist is None or hist.empty or "Close" not in hist:
                continue
            closes = hist["Close"].dropna()
            if closes.empty:
                continue
            try:
                close_float = float(closes.iloc[-1])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(close_float) or close_float <= 0:
                continue
            idx_val = closes.index[-1]
            price_date = idx_val.date() if hasattr(idx_val, "date") else date.today()
            results.append(
                MarketPrice(
                    symbol=symbol,
                    price_date=price_date,
                    close_price=Decimal(str(round(close_float, 4))),
                    currency="USD",
                    source="yfinance",
                )
            )
        return results

    def fetch_sectors(self, symbols: list[str]) -> dict[str, str]:
        import yfinance as yf

        sectors: dict[str, str] = {}
        for raw_symbol in symbols:
            symbol = raw_symbol.strip().upper()
            yf_symbol = symbol.replace(".", "-")
            try:
                info = yf.Ticker(yf_symbol).info or {}
            except Exception:
                continue
            sector = info.get("sector") or (
                "Broad Index / ETF" if info.get("quoteType") == "ETF" else None
            )
            if sector:
                sectors[symbol] = str(sector)
        return sectors


def fetch_benchmark_ath_drawdown(
    symbol: str = "VOO",
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Fetch (current, ath, drawdown_ath_pct) via yfinance adjusted close (period='max')."""
    import yfinance as yf

    yf_symbol = symbol.strip().upper().replace(".", "-")
    try:
        hist = yf.Ticker(yf_symbol).history(period="max")
    except Exception:
        return None, None, None
    if hist is None or hist.empty or "Close" not in hist:
        return None, None, None
    closes = hist["Close"].dropna()
    if closes.empty:
        return None, None, None
    valid = [float(v) for v in closes.tolist() if math.isfinite(float(v)) and float(v) > 0]
    if not valid:
        return None, None, None
    current = valid[-1]
    ath = max(valid)
    drawdown_pct = ((current / ath) - 1.0) * 100.0
    return (
        Decimal(str(round(current, 4))),
        Decimal(str(round(ath, 4))),
        Decimal(str(round(drawdown_pct, 2))),
    )


# Backwards-compatible alias
fetch_benchmark_52w_drawdown = fetch_benchmark_ath_drawdown


def fetch_fred_hy_oas(
    *,
    series_id: str = "BAMLH0A0HYM2",
    timeout_sec: float = 10.0,
) -> tuple[Decimal | None, str | None]:
    """Fetch latest US High Yield OAS (%) from FRED public CSV (no API key required).

    Returns ``(hy_oas_pct, observation_date)`` or ``(None, None)`` on network/parse error.
    """
    import csv
    import io
    import urllib.request

    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "personal-investment-agent/1.6 (read-only)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None, None

    latest_val: Decimal | None = None
    latest_dt: str | None = None
    reader = csv.reader(io.StringIO(raw))
    next(reader, None)  # skip header
    for row in reader:
        if len(row) < 2:
            continue
        dt_str = row[0].strip()
        val_str = row[1].strip()
        if not val_str or val_str == ".":
            continue
        try:
            val = Decimal(val_str)
        except Exception:
            continue
        if val > Decimal("0"):
            latest_val = val.quantize(Decimal("0.01"))
            latest_dt = dt_str
    return latest_val, latest_dt


_CORE_DANJUAN_INDICES: tuple[tuple[str, str, str], ...] = (
    ("SP500", "VOO", "标普500"),
    ("NDX", "QQQM", "纳指100"),
)

_CORE_DIVIDEND_YIELD_ETFS: tuple[tuple[str, str], ...] = (
    ("SCHD", "红利价值"),
    ("VXUS", "国际宽基"),
)


def _quantile_decimal(values: list[Decimal], q: float) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return ordered[lo]
    frac = Decimal(str(pos - lo))
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def _derive_pe_price_bands(
    *,
    pe_ttm: Decimal | None,
    pe_history: list[Decimal],
    current_price: Decimal | None,
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Derive display-only (cheap_upper, fair_mid, expensive_lower) prices from PE quantiles."""
    valid = [p for p in pe_history if p > Decimal("0")]
    if (
        pe_ttm is None
        or pe_ttm <= Decimal("0")
        or current_price is None
        or current_price <= Decimal("0")
        or len(valid) < 10
    ):
        return None, None, None
    implied_eps = current_price / pe_ttm
    q30 = _quantile_decimal(valid, 0.30)
    q50 = _quantile_decimal(valid, 0.50)
    q80 = _quantile_decimal(valid, 0.80)
    cheap = (implied_eps * q30).quantize(Decimal("0.01")) if q30 else None
    fair = (implied_eps * q50).quantize(Decimal("0.01")) if q50 else None
    exp = (implied_eps * q80).quantize(Decimal("0.01")) if q80 else None
    return cheap, fair, exp


def _fetch_danjuan_pe_history(index_code: str, *, timeout_sec: float = 8.0) -> list[Decimal]:
    import json
    import urllib.request

    url = f"https://danjuanfunds.com/djapi/index_eva/pe_history/{index_code.upper()}?day=10y"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:  # noqa: S310
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("index_eva_pe_growths") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[Decimal] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw = row.get("pe")
        try:
            f = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if math.isfinite(f) and f > 0:
            out.append(Decimal(str(f)))
    return out


def _fetch_latest_etf_close(symbol: str) -> Decimal | None:
    try:
        import yfinance as yf

        hist = yf.Ticker(symbol.upper()).history(period="5d")
        if hist is None or hist.empty or "Close" not in hist.columns:
            return None
        val = float(hist["Close"].dropna().iloc[-1])
        if not math.isfinite(val) or val <= 0:
            return None
        return Decimal(str(round(val, 2)))
    except Exception:
        return None


def compute_dividend_yield_bands_from_series(
    dates_prices_divs: list[tuple[date, Decimal, Decimal]],
    *,
    etf_symbol: str,
    name: str,
    source: str = "yfinance_div_yield",
):
    """Compute display-only dividend-yield percentile & inverted price bands from daily series.

    Each tuple is ``(trade_date, close_price, cash_dividend)`` (sorted ascending by date).
    Higher dividend yield indicates cheaper valuation, so ``effective_percentile_pct``
    is ``100 - dividend_yield_percentile_pct``.
    """
    from datetime import timedelta

    from investment_agent.strategy.models import IndexValuationSnapshot

    sym = etf_symbol.upper()
    cleaned = sorted(
        (
            (dt, px, div)
            for dt, px, div in dates_prices_divs
            if px is not None and px > Decimal("0")
        ),
        key=lambda item: item[0],
    )
    if not cleaned:
        return IndexValuationSnapshot(
            index_code=sym,
            etf_symbol=sym,
            name=name,
            valuation_method="dividend_yield_percentile",
            display_only=True,
            source=source,
            fetch_error="缺少历史价格或分红数据",
        )

    first_date = cleaned[0][0]
    rolling_yields: list[Decimal] = []
    window_divs: list[tuple[date, Decimal]] = []
    running_div = Decimal("0")
    latest_date, latest_price, _ = cleaned[-1]
    latest_ttm_div = Decimal("0")
    latest_yield: Decimal | None = None

    for dt, px, div in cleaned:
        if div and div > Decimal("0"):
            window_divs.append((dt, div))
            running_div += div
        cutoff = dt - timedelta(days=365)
        while window_divs and window_divs[0][0] <= cutoff:
            _, old_div = window_divs.pop(0)
            running_div -= old_div
        if (dt - first_date).days >= 365 and running_div > Decimal("0"):
            yld = (running_div / px) * Decimal("100")
            rolling_yields.append(yld)
            latest_ttm_div = running_div
            latest_yield = yld

    if latest_yield is None or latest_ttm_div <= Decimal("0") or not rolling_yields:
        return IndexValuationSnapshot(
            index_code=sym,
            etf_symbol=sym,
            name=name,
            valuation_method="dividend_yield_percentile",
            current_price=latest_price.quantize(Decimal("0.01")),
            as_of_date=latest_date.isoformat(),
            display_only=True,
            source=source,
            fetch_error="分红样本不足 1 年",
        )

    below_or_eq = sum(1 for y in rolling_yields if y <= latest_yield)
    yield_pct_rank = (
        (Decimal(below_or_eq) / Decimal(len(rolling_yields))) * Decimal("100")
    ).quantize(Decimal("0.1"))

    q70_y = _quantile_decimal(rolling_yields, 0.70)  # higher yield = cheaper
    q50_y = _quantile_decimal(rolling_yields, 0.50)
    q20_y = _quantile_decimal(rolling_yields, 0.20)  # lower yield = more expensive

    def _px_from_yield(y_pct: Decimal | None) -> Decimal | None:
        if y_pct is None or y_pct <= Decimal("0"):
            return None
        return (latest_ttm_div / (y_pct / Decimal("100"))).quantize(Decimal("0.01"))

    return IndexValuationSnapshot(
        index_code=sym,
        etf_symbol=sym,
        name=name,
        valuation_method="dividend_yield_percentile",
        current_price=latest_price.quantize(Decimal("0.01")),
        dividend_yield_ttm_pct=latest_yield.quantize(Decimal("0.01")),
        dividend_yield_percentile_pct=yield_pct_rank,
        cheap_upper_price=_px_from_yield(q70_y),
        fair_mid_price=_px_from_yield(q50_y),
        expensive_lower_price=_px_from_yield(q20_y),
        display_only=True,
        as_of_date=latest_date.isoformat(),
        source=source,
    )


def fetch_dividend_yield_etf_valuation(etf_symbol: str, *, name: str):
    """Fetch 10Y daily history & dividends via yfinance and derive display-only yield bands."""
    from investment_agent.strategy.models import IndexValuationSnapshot

    sym = etf_symbol.upper()
    try:
        import yfinance as yf

        hist = yf.Ticker(sym).history(period="10y", actions=True)
        if hist is None or hist.empty or "Close" not in hist.columns:
            return IndexValuationSnapshot(
                index_code=sym,
                etf_symbol=sym,
                name=name,
                valuation_method="dividend_yield_percentile",
                display_only=True,
                source="yfinance_div_yield",
                fetch_error="yfinance 未返回历史行情",
            )
        series: list[tuple[date, Decimal, Decimal]] = []
        has_div_col = "Dividends" in hist.columns
        for idx, row in hist.iterrows():
            px_raw = row["Close"]
            try:
                px_f = float(px_raw)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(px_f) or px_f <= 0:
                continue
            div_f = 0.0
            if has_div_col:
                try:
                    cand = float(row["Dividends"])
                    if math.isfinite(cand) and cand > 0:
                        div_f = cand
                except (TypeError, ValueError):
                    div_f = 0.0
            dt_val = idx.date() if hasattr(idx, "date") else date.fromisoformat(str(idx)[:10])
            series.append((dt_val, Decimal(str(px_f)), Decimal(str(div_f))))
        return compute_dividend_yield_bands_from_series(series, etf_symbol=sym, name=name)
    except Exception as exc:
        return IndexValuationSnapshot(
            index_code=sym,
            etf_symbol=sym,
            name=name,
            valuation_method="dividend_yield_percentile",
            display_only=True,
            source="yfinance_div_yield",
            fetch_error=f"拉取失败: {type(exc).__name__}",
        )


def fetch_danjuan_index_valuation(
    index_code: str,
    *,
    etf_symbol: str,
    fallback_name: str = "",
    timeout_sec: float = 10.0,
):
    """Fetch display-only TTM P/E and historical percentile from Danjuan public JSON.

    Degrades gracefully (returns ``pe_ttm=None`` with ``fetch_error``) on any network/parse failure.
    """
    import json
    import urllib.request

    from investment_agent.strategy.models import IndexValuationSnapshot

    code = index_code.strip().upper()
    url = f"https://danjuanfunds.com/djapi/index_eva/detail/{code}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:  # noqa: S310
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return IndexValuationSnapshot(
            index_code=code,
            etf_symbol=etf_symbol.upper(),
            name=fallback_name or code,
            fetch_error=f"拉取失败: {type(exc).__name__}",
        )

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return IndexValuationSnapshot(
            index_code=code,
            etf_symbol=etf_symbol.upper(),
            name=fallback_name or code,
            fetch_error="返回数据格式异常",
        )

    def _to_dec(raw: object, scale: int = 1, places: str = "0.01") -> Decimal | None:
        if raw is None:
            return None
        try:
            f = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        if not math.isfinite(f) or f <= 0:
            return None
        return (Decimal(str(f)) * Decimal(scale)).quantize(Decimal(places))

    as_of_date: str | None = None
    raw_ts = data.get("ts")
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        try:
            as_of_date = datetime.fromtimestamp(raw_ts / 1000.0, tz=UTC).date().isoformat()
        except Exception:
            as_of_date = None
    if not as_of_date and isinstance(data.get("date"), str) and data["date"].strip():
        as_of_date = data["date"].strip()

    pe_ttm = _to_dec(data.get("pe"), scale=1, places="0.01")
    current_price = _fetch_latest_etf_close(etf_symbol)
    pe_hist = _fetch_danjuan_pe_history(code, timeout_sec=min(timeout_sec, 8.0))
    cheap_px, fair_px, exp_px = _derive_pe_price_bands(
        pe_ttm=pe_ttm,
        pe_history=pe_hist,
        current_price=current_price,
    )

    return IndexValuationSnapshot(
        index_code=code,
        etf_symbol=etf_symbol.upper(),
        name=str(data.get("name") or fallback_name or code),
        valuation_method="pe_percentile",
        current_price=current_price,
        pe_ttm=pe_ttm,
        pe_percentile_pct=_to_dec(data.get("pe_percentile"), scale=100, places="0.1"),
        pb=_to_dec(data.get("pb"), scale=1, places="0.01"),
        pb_percentile_pct=_to_dec(data.get("pb_percentile"), scale=100, places="0.1"),
        cheap_upper_price=cheap_px,
        fair_mid_price=fair_px,
        expensive_lower_price=exp_px,
        display_only=True,
        as_of_date=as_of_date,
        source="danjuan",
    )


def fetch_core_index_valuations(*, offline: bool = False) -> list:
    """Fetch 4 Core ETFs (VOO/QQQM PE bands + SCHD/VXUS dividend-yield bands, display-only)."""
    from investment_agent.strategy.models import IndexValuationSnapshot

    if offline:
        return [
            IndexValuationSnapshot(
                index_code="SP500",
                etf_symbol="VOO",
                name="标普500",
                valuation_method="pe_percentile",
                current_price=Decimal("540.00"),
                pe_ttm=Decimal("22.14"),
                pe_percentile_pct=Decimal("21.2"),
                pb=Decimal("5.06"),
                pb_percentile_pct=Decimal("82.5"),
                cheap_upper_price=Decimal("515.00"),
                fair_mid_price=Decimal("560.00"),
                expensive_lower_price=Decimal("635.00"),
                display_only=True,
                as_of_date="2026-12-18",
                source="offline_sample",
            ),
            IndexValuationSnapshot(
                index_code="NDX",
                etf_symbol="QQQM",
                name="纳指100",
                valuation_method="pe_percentile",
                current_price=Decimal("210.00"),
                pe_ttm=Decimal("25.07"),
                pe_percentile_pct=Decimal("12.8"),
                pb=Decimal("7.93"),
                pb_percentile_pct=Decimal("54.7"),
                cheap_upper_price=Decimal("205.00"),
                fair_mid_price=Decimal("230.00"),
                expensive_lower_price=Decimal("265.00"),
                display_only=True,
                as_of_date="2026-12-18",
                source="offline_sample",
            ),
            IndexValuationSnapshot(
                index_code="SCHD",
                etf_symbol="SCHD",
                name="红利价值",
                valuation_method="dividend_yield_percentile",
                current_price=Decimal("28.50"),
                dividend_yield_ttm_pct=Decimal("3.65"),
                dividend_yield_percentile_pct=Decimal("62.0"),
                cheap_upper_price=Decimal("27.00"),
                fair_mid_price=Decimal("29.50"),
                expensive_lower_price=Decimal("34.00"),
                display_only=True,
                as_of_date="2026-12-18",
                source="offline_sample",
            ),
            IndexValuationSnapshot(
                index_code="VXUS",
                etf_symbol="VXUS",
                name="国际宽基",
                valuation_method="dividend_yield_percentile",
                current_price=Decimal("62.00"),
                dividend_yield_ttm_pct=Decimal("3.10"),
                dividend_yield_percentile_pct=Decimal("55.0"),
                cheap_upper_price=Decimal("58.00"),
                fair_mid_price=Decimal("64.00"),
                expensive_lower_price=Decimal("73.00"),
                display_only=True,
                as_of_date="2026-12-18",
                source="offline_sample",
            ),
        ]

    items = [
        fetch_danjuan_index_valuation(code, etf_symbol=etf, fallback_name=name)
        for code, etf, name in _CORE_DANJUAN_INDICES
    ]
    items.extend(
        fetch_dividend_yield_etf_valuation(etf, name=name)
        for etf, name in _CORE_DIVIDEND_YIELD_ETFS
    )
    return items

