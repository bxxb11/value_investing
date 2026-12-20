"""Market price and sector providers (yfinance + static offline test provider)."""

from __future__ import annotations

import math
from datetime import date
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

