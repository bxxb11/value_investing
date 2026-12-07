"""Macro tri-factor signal provider for Scheme 5+3 SGOV Shield deployment.

Fetches official, zero-scraping macro indicators:
- FRED public CSVs: BAA10Y (Moody's Baa - 10Y Treasury credit spread),
  DFII10 (10Y TIPS real yield), T10Y2Y (10Y-2Y Treasury yield curve).
- Yahoo Finance (yfinance): ^VIX, benchmark ETF (VOO) ATH drawdown, and trailing P/E
  for computing live Real Excess Earnings Yield (ECY = 100 / PE - DFII10), with optional
  explicit Shiller CAPE override.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

import httpx
from pydantic import BaseModel, Field

FRED_CSV_URL_TEMPLATE = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class MacroTriFactorSnapshot(BaseModel):
    """Point-in-time macro valuation, credit spread, and fear/drawdown snapshot."""

    as_of: datetime = Field(default_factory=lambda: datetime.now(UTC))
    benchmark_symbol: str = "VOO"
    benchmark_price: Decimal | None = None
    benchmark_ath: Decimal | None = None
    benchmark_drawdown_pct: Decimal | None = None
    vix: Decimal | None = None
    baa10y_spread_pct: Decimal | None = None
    baa10y_date: str | None = None
    t10y2y_spread_pct: Decimal | None = None
    t10y2y_date: str | None = None
    real_10y_yield_pct: Decimal | None = None
    real_10y_date: str | None = None
    valuation_multiple: Decimal | None = None
    ecy_pct: Decimal | None = None
    ecy_methodology: str = ""
    sources: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def has_any_trigger_input(self) -> bool:
        """Return True if at least one primary trigger input (BAA10Y, VIX, or DD) is available."""
        return (
            self.baa10y_spread_pct is not None
            or self.vix is not None
            or self.benchmark_drawdown_pct is not None
        )


class MacroSignalsProvider(Protocol):
    """Protocol for fetching macro tri-factor shield inputs."""

    def fetch_macro_signals(
        self,
        *,
        benchmark_symbol: str = "VOO",
        cape_override: Decimal | None = None,
        fallback_pe: Decimal | None = None,
        as_of: datetime | None = None,
    ) -> MacroTriFactorSnapshot: ...


class StaticMacroSignalsProvider:
    """Deterministic in-memory macro provider for tests and offline runs."""

    def __init__(self, snapshot: MacroTriFactorSnapshot) -> None:
        self._snapshot = snapshot

    def fetch_macro_signals(
        self,
        *,
        benchmark_symbol: str = "VOO",
        cape_override: Decimal | None = None,
        fallback_pe: Decimal | None = None,
        as_of: datetime | None = None,
    ) -> MacroTriFactorSnapshot:
        snap = self._snapshot.model_copy(deep=True)
        if as_of is not None:
            snap.as_of = as_of
        if benchmark_symbol and snap.benchmark_symbol != benchmark_symbol.upper():
            snap.benchmark_symbol = benchmark_symbol.upper()
        if cape_override is not None and cape_override > Decimal("0"):
            snap.valuation_multiple = _q2(cape_override)
            if snap.real_10y_yield_pct is not None:
                earnings_yield = (Decimal("100") / cape_override)
                snap.ecy_pct = _q2(earnings_yield - snap.real_10y_yield_pct)
                snap.ecy_methodology = "Explicit CAPE Override - Real 10Y TIPS Yield"
        return snap


def build_default_offline_macro_provider() -> StaticMacroSignalsProvider:
    """Create a realistic calm-market offline macro snapshot for deterministic CLI/tests."""
    return StaticMacroSignalsProvider(
        MacroTriFactorSnapshot(
            as_of=datetime(2026, 11, 27, 16, 0, tzinfo=UTC),
            benchmark_symbol="VOO",
            benchmark_price=Decimal("680.00"),
            benchmark_ath=Decimal("700.00"),
            benchmark_drawdown_pct=Decimal("-2.86"),
            vix=Decimal("17.40"),
            baa10y_spread_pct=Decimal("1.62"),
            baa10y_date="2026-11-26",
            t10y2y_spread_pct=Decimal("0.28"),
            t10y2y_date="2026-11-27",
            real_10y_yield_pct=Decimal("2.15"),
            real_10y_date="2026-11-26",
            valuation_multiple=Decimal("24.50"),
            ecy_pct=Decimal("1.93"),
            ecy_methodology="Offline Sample (1/PE - Real 10Y TIPS)",
            sources=["offline_sample"],
        )
    )


def parse_latest_fred_csv(csv_text: str) -> tuple[str, Decimal] | None:
    """Parse the latest valid (date_str, Decimal) observation from a FRED graph CSV."""
    lines = csv_text.strip().splitlines()
    if len(lines) < 2:
        return None
    for line in reversed(lines[1:]):
        parts = line.strip().split(",")
        if len(parts) < 2:
            continue
        obs_date = parts[0].strip()
        raw_val = parts[1].strip()
        if not raw_val or raw_val == ".":
            continue
        try:
            return obs_date, _q2(Decimal(raw_val))
        except Exception:
            continue
    return None


class LiveMacroSignalsProvider:
    """Live macro tri-factor fetcher using FRED public CSVs and yfinance."""

    def __init__(self, *, timeout_seconds: float = 12.0) -> None:
        self._timeout = timeout_seconds

    def _fetch_fred_series(
        self,
        client: httpx.Client,
        series_id: str,
        warnings: list[str],
    ) -> tuple[str, Decimal] | None:
        url = FRED_CSV_URL_TEMPLATE.format(series_id=series_id)
        try:
            resp = client.get(url)
            resp.raise_for_status()
        except Exception as exc:
            warnings.append(f"FRED {series_id} fetch failed: {exc}")
            return None
        parsed = parse_latest_fred_csv(resp.text)
        if parsed is None:
            warnings.append(f"FRED {series_id} CSV contained no valid observations.")
        return parsed

    def fetch_macro_signals(
        self,
        *,
        benchmark_symbol: str = "VOO",
        cape_override: Decimal | None = None,
        fallback_pe: Decimal | None = None,
        as_of: datetime | None = None,
    ) -> MacroTriFactorSnapshot:
        import yfinance as yf

        sym = benchmark_symbol.strip().upper() or "VOO"
        warnings: list[str] = []
        sources: list[str] = []

        baa10y_val: Decimal | None = None
        baa10y_date: str | None = None
        dfii10_val: Decimal | None = None
        dfii10_date: str | None = None
        t10y2y_val: Decimal | None = None
        t10y2y_date: str | None = None

        with httpx.Client(timeout=self._timeout, follow_redirects=True) as client:
            baa = self._fetch_fred_series(client, "BAA10Y", warnings)
            if baa is not None:
                baa10y_date, baa10y_val = baa
                sources.append("FRED:BAA10Y")

            dfii = self._fetch_fred_series(client, "DFII10", warnings)
            if dfii is not None:
                dfii10_date, dfii10_val = dfii
                sources.append("FRED:DFII10")

            curve = self._fetch_fred_series(client, "T10Y2Y", warnings)
            if curve is not None:
                t10y2y_date, t10y2y_val = curve
                sources.append("FRED:T10Y2Y")

        # Fetch ^VIX
        vix_val: Decimal | None = None
        try:
            vix_hist = yf.Ticker("^VIX").history(period="5d")
            if vix_hist is not None and not vix_hist.empty:
                close_v = vix_hist["Close"].dropna()
                if not close_v.empty:
                    vix_val = _q2(Decimal(str(float(close_v.iloc[-1]))))
                    sources.append("yfinance:^VIX")
        except Exception as exc:
            warnings.append(f"yfinance ^VIX fetch failed: {exc}")

        # Fetch benchmark ETF ATH drawdown and trailing P/E
        bench_price: Decimal | None = None
        bench_ath: Decimal | None = None
        bench_dd: Decimal | None = None
        live_pe: Decimal | None = None

        try:
            ticker = yf.Ticker(sym)
            hist = ticker.history(period="max", auto_adjust=True)
            if hist is not None and not hist.empty:
                closes = hist["Close"].dropna()
                if not closes.empty:
                    last_px = float(closes.iloc[-1])
                    ath_px = float(closes.max())
                    if ath_px > 0:
                        bench_price = _q2(Decimal(str(last_px)))
                        bench_ath = _q2(Decimal(str(ath_px)))
                        bench_dd = _q2(Decimal(str(((last_px / ath_px) - 1.0) * 100.0)))
                        sources.append(f"yfinance:{sym}")
            info = ticker.info or {}
            raw_pe = info.get("trailingPE") or info.get("forwardPE")
            if raw_pe is not None and float(raw_pe) > 0:
                live_pe = _q2(Decimal(str(float(raw_pe))))
        except Exception as exc:
            warnings.append(f"yfinance {sym} fetch failed: {exc}")

        # Compute ECY = (100 / valuation_multiple) - DFII10
        valuation_multiple: Decimal | None = None
        ecy_pct: Decimal | None = None
        ecy_methodology = ""

        if cape_override is not None and cape_override > Decimal("0"):
            valuation_multiple = _q2(cape_override)
            ecy_methodology = "Explicit Shiller CAPE Override - FRED DFII10 (Real 10Y)"
        elif live_pe is not None and live_pe > Decimal("0"):
            valuation_multiple = live_pe
            ecy_methodology = f"Live {sym} Earnings Yield (1/Trailing P/E) - FRED DFII10 (Real 10Y)"
        elif fallback_pe is not None and fallback_pe > Decimal("0"):
            valuation_multiple = _q2(fallback_pe)
            ecy_methodology = f"Diagnostics {sym} P/E Fallback - FRED DFII10 (Real 10Y)"
        else:
            warnings.append(
                f"Valuation multiple unavailable for {sym}; ECY valuation gate degraded."
            )

        if valuation_multiple is not None and dfii10_val is not None:
            earnings_yield_pct = Decimal("100") / valuation_multiple
            ecy_pct = _q2(earnings_yield_pct - dfii10_val)
        elif valuation_multiple is not None:
            warnings.append("FRED DFII10 real 10Y yield unavailable; ECY cannot be computed.")

        return MacroTriFactorSnapshot(
            as_of=as_of or datetime.now(UTC),
            benchmark_symbol=sym,
            benchmark_price=bench_price,
            benchmark_ath=bench_ath,
            benchmark_drawdown_pct=bench_dd,
            vix=vix_val,
            baa10y_spread_pct=baa10y_val,
            baa10y_date=baa10y_date,
            t10y2y_spread_pct=t10y2y_val,
            t10y2y_date=t10y2y_date,
            real_10y_yield_pct=dfii10_val,
            real_10y_date=dfii10_date,
            valuation_multiple=valuation_multiple,
            ecy_pct=ecy_pct,
            ecy_methodology=ecy_methodology,
            sources=sources,
            warnings=warnings,
        )
