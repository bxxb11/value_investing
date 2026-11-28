"""Market price and sector providers (yfinance + static offline test provider)."""

from __future__ import annotations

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
            if hist is None or hist.empty:
                continue
            last_row = hist.iloc[-1]
            close_val = last_row.get("Close")
            if close_val is None:
                continue
            idx_val = hist.index[-1]
            price_date = idx_val.date() if hasattr(idx_val, "date") else date.today()
            results.append(
                MarketPrice(
                    symbol=symbol,
                    price_date=price_date,
                    close_price=Decimal(str(round(float(close_val), 4))),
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
