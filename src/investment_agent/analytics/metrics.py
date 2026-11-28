"""Deterministic portfolio return metrics and IPS constraint checks."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.models.domain import AssetType, PortfolioSnapshot


class ConcentrationReport(BaseModel):
    """Single-equity, sector, and investable cash concentration metrics."""

    single_stock_weights_pct: dict[str, Decimal] = Field(default_factory=dict)
    etf_and_fund_weights_pct: dict[str, Decimal] = Field(default_factory=dict)
    sector_weights_pct: dict[str, Decimal] = Field(default_factory=dict)
    investable_cash_usd: Decimal = Decimal("0")
    investable_cash_pct: Decimal = Decimal("0")


class IPSConstraintCheck(BaseModel):
    """Result of evaluating a PortfolioSnapshot against the Investment Constitution."""

    passed: bool
    breached_single_stocks: dict[str, Decimal] = Field(default_factory=dict)
    breached_sectors: dict[str, Decimal] = Field(default_factory=dict)
    cash_floor_breached: bool = False
    drawdown_review_triggered: bool = False
    drawdown_pct: Decimal | None = None
    concentration: ConcentrationReport
    warnings: list[str] = Field(default_factory=list)


def compute_xirr(
    cashflows: list[tuple[date, Decimal]],
    *,
    max_iterations: int = 100,
    tolerance: float = 1e-9,
) -> Decimal | None:
    """Compute annualized Money-Weighted Return (XIRR) from dated cashflows.

    Negative amounts represent capital outflows (buys/deposits); positive amounts
    represent inflows (dividends/withdrawals/ending portfolio value).
    """
    if len(cashflows) < 2:
        return None
    has_pos = any(amt > Decimal("0") for _, amt in cashflows)
    has_neg = any(amt < Decimal("0") for _, amt in cashflows)
    if not (has_pos and has_neg):
        return None

    ordered = sorted(cashflows, key=lambda item: item[0])
    d0 = ordered[0][0]
    points = [((dt - d0).days / 365.0, float(amt)) for dt, amt in ordered]

    def npv(rate: float) -> float:
        base = 1.0 + rate
        if base <= 0.0:
            return float("inf")
        return sum(amt / (base**years) for years, amt in points)

    # Bracketed bisection search across [-0.99, 10.0] for numerical stability
    low = -0.99
    high = 10.0
    f_low = npv(low)
    f_high = npv(high)
    if f_low * f_high > 0:
        return None

    for _ in range(max_iterations):
        mid = (low + high) / 2.0
        f_mid = npv(mid)
        if abs(f_mid) < tolerance or (high - low) / 2.0 < tolerance:
            return Decimal(str(round(mid, 6)))
        if f_low * f_mid <= 0:
            high = mid
            f_high = f_mid
        else:
            low = mid
            f_low = f_mid

    return Decimal(str(round((low + high) / 2.0, 6)))


def compute_twr(subperiod_returns: list[Decimal]) -> Decimal:
    """Compute cumulative Time-Weighted Return from subperiod decimal returns (e.g. 0.02 = 2%)."""
    compounded = Decimal("1")
    for ret in subperiod_returns:
        compounded *= Decimal("1") + ret
    return (compounded - Decimal("1")).quantize(Decimal("0.000001"))


def compute_cagr(
    start_value: Decimal,
    end_value: Decimal,
    years: Decimal,
) -> Decimal | None:
    """Compute Compound Annual Growth Rate over ``years``."""
    if start_value <= Decimal("0") or end_value <= Decimal("0") or years <= Decimal("0"):
        return None
    ratio = float(end_value / start_value)
    exponent = 1.0 / float(years)
    cagr = (ratio**exponent) - 1.0
    return Decimal(str(round(cagr, 6)))


def compute_drawdown_pct(peak_value: Decimal, current_value: Decimal) -> Decimal:
    """Return peak-to-current percentage drawdown (0 if at or above peak)."""
    if peak_value <= Decimal("0") or current_value >= peak_value:
        return Decimal("0.00")
    dd = ((peak_value - current_value) / peak_value) * Decimal("100")
    return dd.quantize(Decimal("0.01"))


def evaluate_ips_constraints(
    snapshot: PortfolioSnapshot,
    constitution: InvestmentConstitution,
    *,
    sector_by_symbol: dict[str, str] | None = None,
    peak_nlv: Decimal | None = None,
) -> IPSConstraintCheck:
    """Evaluate portfolio concentration, cash floor, and drawdown rules against IPS."""
    sectors_map = {k.upper(): v for k, v in (sector_by_symbol or {}).items()}
    nlv = snapshot.net_liquidation_value

    single_stocks: dict[str, Decimal] = {}
    etf_funds: dict[str, Decimal] = {}
    sector_totals: dict[str, Decimal] = defaultdict(Decimal)

    for agg in snapshot.aggregated_positions:
        if agg.asset_type == AssetType.EQUITY:
            single_stocks[agg.symbol] = agg.weight_pct
        else:
            etf_funds[agg.symbol] = agg.weight_pct

        sector = sectors_map.get(
            agg.symbol.upper(),
            "Broad Index / ETF"
            if agg.asset_type in {AssetType.ETF, AssetType.MUTUAL_FUND}
            else "Unclassified",
        )
        sector_totals[sector] += agg.total_market_value

    sector_weights: dict[str, Decimal] = {}
    for sector, mv in sector_totals.items():
        pct = (
            ((mv / nlv) * Decimal("100")).quantize(Decimal("0.01")) if nlv > 0 else Decimal("0.00")
        )
        sector_weights[sector] = pct

    emergency_min = constitution.get_parameter_decimal("emergency_cash_min_usd") or Decimal("0")
    tax_min = constitution.get_parameter_decimal("tax_reserve_min_usd") or Decimal("0")
    investable_cash = max(Decimal("0"), snapshot.total_cash - emergency_min - tax_min)
    investable_cash_pct = (
        ((investable_cash / nlv) * Decimal("100")).quantize(Decimal("0.01"))
        if nlv > Decimal("0")
        else Decimal("0.00")
    )

    concentration = ConcentrationReport(
        single_stock_weights_pct=single_stocks,
        etf_and_fund_weights_pct=etf_funds,
        sector_weights_pct=sector_weights,
        investable_cash_usd=investable_cash.quantize(Decimal("0.01")),
        investable_cash_pct=investable_cash_pct,
    )

    warnings: list[str] = []
    breached_stocks: dict[str, Decimal] = {}
    breached_sectors: dict[str, Decimal] = {}
    cash_breached = False
    drawdown_triggered = False
    dd_pct: Decimal | None = None

    stock_cap = constitution.get_parameter_decimal("max_single_stock_pct")
    if stock_cap is not None:
        for sym, weight in single_stocks.items():
            if weight > stock_cap:
                if constitution.is_blocking_rule("max_single_stock_pct"):
                    breached_stocks[sym] = weight
                warnings.append(
                    f"Single-stock cap breach: {sym} is {weight}% (limit {stock_cap}%)."
                )

    sector_cap = constitution.get_parameter_decimal("max_sector_pct")
    if sector_cap is not None:
        for sector, weight in sector_weights.items():
            if sector == "Broad Index / ETF":
                continue
            if weight > sector_cap:
                if constitution.is_blocking_rule("max_sector_pct"):
                    breached_sectors[sector] = weight
                warnings.append(f"Sector cap breach: {sector} is {weight}% (limit {sector_cap}%).")

    cash_floor = constitution.get_parameter_decimal("investable_cash_min_pct")
    if cash_floor is not None and investable_cash_pct < cash_floor:
        if constitution.is_blocking_rule("investable_cash_min_pct"):
            cash_breached = True
        warnings.append(
            f"Investable cash below floor: {investable_cash_pct}% (floor {cash_floor}%)."
        )

    dd_threshold = constitution.get_parameter_decimal("drawdown_review_threshold_pct")
    if peak_nlv is not None and dd_threshold is not None:
        dd_pct = compute_drawdown_pct(peak_nlv, nlv)
        if dd_pct >= dd_threshold:
            drawdown_triggered = True
            warnings.append(
                f"Portfolio drawdown review triggered: {dd_pct}% >= {dd_threshold}% threshold."
            )

    passed = not (breached_stocks or breached_sectors or cash_breached)
    return IPSConstraintCheck(
        passed=passed,
        breached_single_stocks=breached_stocks,
        breached_sectors=breached_sectors,
        cash_floor_breached=cash_breached,
        drawdown_review_triggered=drawdown_triggered,
        drawdown_pct=dd_pct,
        concentration=concentration,
        warnings=warnings,
    )
