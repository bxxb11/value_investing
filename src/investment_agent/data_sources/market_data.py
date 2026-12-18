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


def fetch_benchmark_52w_drawdown(
    symbol: str = "VOO",
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    """Fetch (current_price, high_52w, drawdown_52w_pct) for a benchmark ETF via yfinance."""
    import yfinance as yf

    yf_symbol = symbol.strip().upper().replace(".", "-")
    try:
        hist = yf.Ticker(yf_symbol).history(period="1y")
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
    high_52w = max(valid)
    drawdown_pct = ((current / high_52w) - 1.0) * 100.0
    return (
        Decimal(str(round(current, 4))),
        Decimal(str(round(high_52w, 4))),
        Decimal(str(round(drawdown_pct, 2))),
    )
