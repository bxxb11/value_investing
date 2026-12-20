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

    return IndexValuationSnapshot(
        index_code=code,
        etf_symbol=etf_symbol.upper(),
        name=str(data.get("name") or fallback_name or code),
        pe_ttm=_to_dec(data.get("pe"), scale=1, places="0.01"),
        pe_percentile_pct=_to_dec(data.get("pe_percentile"), scale=100, places="0.1"),
        pb=_to_dec(data.get("pb"), scale=1, places="0.01"),
        pb_percentile_pct=_to_dec(data.get("pb_percentile"), scale=100, places="0.1"),
        as_of_date=as_of_date,
        source="danjuan",
    )


def fetch_core_index_valuations(*, offline: bool = False) -> list:
    """Fetch SP500 (VOO) and NDX (QQQM) valuation snapshots for display-only thermometer."""
    from investment_agent.strategy.models import IndexValuationSnapshot

    if offline:
        return [
            IndexValuationSnapshot(
                index_code="SP500",
                etf_symbol="VOO",
                name="标普500",
                pe_ttm=Decimal("22.14"),
                pe_percentile_pct=Decimal("21.2"),
                pb=Decimal("5.06"),
                pb_percentile_pct=Decimal("82.5"),
                as_of_date="2026-12-18",
                source="offline_sample",
            ),
            IndexValuationSnapshot(
                index_code="NDX",
                etf_symbol="QQQM",
                name="纳指100",
                pe_ttm=Decimal("25.07"),
                pe_percentile_pct=Decimal("12.8"),
                pb=Decimal("7.93"),
                pb_percentile_pct=Decimal("54.7"),
                as_of_date="2026-12-18",
                source="offline_sample",
            ),
        ]

    return [
        fetch_danjuan_index_valuation(code, etf_symbol=etf, fallback_name=name)
        for code, etf, name in _CORE_DANJUAN_INDICES
    ]


