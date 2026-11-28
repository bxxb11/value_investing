"""P0 Data Quality Gate checks — blocks formal recommendations on critical anomalies."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from investment_agent.models.domain import (
    CashBalance,
    DataQualityIssue,
    DataQualityReport,
    DataQualitySeverity,
    DataQualityStatus,
    MarketPrice,
    Position,
    ReconciliationResult,
)

# Standard US equity market holidays (2025-2027) for trading-day staleness checks
US_MARKET_HOLIDAYS: set[date] = {
    # 2025
    date(2025, 1, 1),
    date(2025, 1, 20),
    date(2025, 2, 17),
    date(2025, 4, 18),
    date(2025, 5, 26),
    date(2025, 6, 19),
    date(2025, 7, 4),
    date(2025, 9, 1),
    date(2025, 11, 27),
    date(2025, 12, 25),
    # 2026
    date(2026, 1, 1),
    date(2026, 1, 19),
    date(2026, 2, 16),
    date(2026, 4, 3),
    date(2026, 5, 25),
    date(2026, 6, 19),
    date(2026, 7, 3),
    date(2026, 9, 7),
    date(2026, 11, 26),
    date(2026, 12, 25),
    # 2027
    date(2027, 1, 1),
    date(2027, 1, 18),
    date(2027, 2, 15),
    date(2027, 3, 26),
    date(2027, 5, 31),
    date(2027, 6, 18),
    date(2027, 7, 5),
    date(2027, 9, 6),
    date(2027, 11, 25),
    date(2027, 12, 24),
}


class DataQualityBlockedError(RuntimeError):
    """Raised when P0 Data Quality Gate blocks formal trade recommendations."""

    def __init__(self, report: DataQualityReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.critical_issues)
        super().__init__(f"Recommendations blocked by P0 Data Quality Gate: {codes}")


def trading_days_between(
    start_date: date,
    end_date: date,
    *,
    holidays: set[date] | None = None,
) -> int:
    """Count US market trading days strictly after ``start_date`` up to ``end_date``."""
    if end_date <= start_date:
        return 0
    holiday_set = holidays if holidays is not None else US_MARKET_HOLIDAYS
    count = 0
    cursor = start_date + timedelta(days=1)
    while cursor <= end_date:
        if cursor.weekday() < 5 and cursor not in holiday_set:
            count += 1
        cursor += timedelta(days=1)
    return count


def run_data_quality_gate(
    *,
    positions: list[Position],
    cash_balances: list[CashBalance],
    reconciliation: ReconciliationResult,
    market_prices: list[MarketPrice] | None = None,
    extra_issues: list[DataQualityIssue] | None = None,
    reference_date: date | None = None,
    max_stale_trading_days: int = 1,
    checked_at: datetime | None = None,
) -> DataQualityReport:
    """Evaluate all P0 Data Quality rules and return a DataQualityReport."""
    now_ts = checked_at or datetime.now(UTC)
    ref_date = reference_date or now_ts.date()
    issues: list[DataQualityIssue] = list(reconciliation.issues)

    if extra_issues:
        issues.extend(extra_issues)

    if not positions and not cash_balances:
        issues.append(
            DataQualityIssue(
                code="EMPTY_PORTFOLIO",
                severity=DataQualitySeverity.CRITICAL,
                message="Both positions and cash_balances are empty; cannot evaluate portfolio.",
                blocks_recommendations=True,
            )
        )

    for pos in positions:
        if pos.quantity is None or pos.quantity <= 0:
            issues.append(
                DataQualityIssue(
                    code="MISSING_QUANTITY",
                    severity=DataQualitySeverity.CRITICAL,
                    message=(
                        f"Position {pos.symbol} in {pos.account_id} has "
                        "missing/non-positive quantity."
                    ),
                    account_id=pos.account_id,
                    symbol=pos.symbol,
                    blocks_recommendations=True,
                )
            )
        if pos.average_cost is None:
            issues.append(
                DataQualityIssue(
                    code="MISSING_COST_BASIS",
                    severity=DataQualitySeverity.CRITICAL,
                    message=f"Position {pos.symbol} in {pos.account_id} is missing average_cost.",
                    account_id=pos.account_id,
                    symbol=pos.symbol,
                    blocks_recommendations=True,
                )
            )
        if pos.market_price is None:
            issues.append(
                DataQualityIssue(
                    code="MISSING_PRICE",
                    severity=DataQualitySeverity.CRITICAL,
                    message=f"Position {pos.symbol} in {pos.account_id} is missing market_price.",
                    account_id=pos.account_id,
                    symbol=pos.symbol,
                    blocks_recommendations=True,
                )
            )

    if market_prices is not None:
        latest_by_symbol: dict[str, MarketPrice] = {}
        for mp in market_prices:
            prev = latest_by_symbol.get(mp.symbol)
            if prev is None or mp.price_date > prev.price_date:
                latest_by_symbol[mp.symbol] = mp

        position_symbols = {pos.symbol for pos in positions}
        for sym in sorted(position_symbols):
            mp = latest_by_symbol.get(sym)
            if mp is None:
                issues.append(
                    DataQualityIssue(
                        code="MISSING_PRICE",
                        severity=DataQualitySeverity.CRITICAL,
                        message=f"No market_prices entry found for held symbol {sym}.",
                        symbol=sym,
                        blocks_recommendations=True,
                    )
                )
                continue
            age_trading_days = trading_days_between(mp.price_date, ref_date)
            if age_trading_days > max_stale_trading_days:
                issues.append(
                    DataQualityIssue(
                        code="PRICE_STALE",
                        severity=DataQualitySeverity.CRITICAL,
                        message=(
                            f"Market price for {sym} is stale by {age_trading_days} trading days "
                            f"(price_date={mp.price_date}, reference_date={ref_date})."
                        ),
                        symbol=sym,
                        blocks_recommendations=True,
                        details={
                            "price_date": mp.price_date.isoformat(),
                            "reference_date": ref_date.isoformat(),
                            "age_trading_days": age_trading_days,
                        },
                    )
                )

    has_critical = any(issue.severity == DataQualitySeverity.CRITICAL for issue in issues)
    has_warning = any(issue.severity == DataQualitySeverity.WARNING for issue in issues)

    if has_critical:
        status = DataQualityStatus.BLOCKED
        passed = False
    elif has_warning:
        status = DataQualityStatus.WARNING
        passed = True
    else:
        status = DataQualityStatus.PASSED
        passed = True

    return DataQualityReport(
        passed=passed,
        status=status,
        issues=issues,
        checked_at=now_ts,
    )


def assert_recommendations_allowed(report: DataQualityReport) -> None:
    """Enforce PRD §4.2 P0 gate: raise DataQualityBlockedError if recommendations are blocked."""
    if not report.passed or any(issue.blocks_recommendations for issue in report.issues):
        raise DataQualityBlockedError(report)
