"""P0 Data Quality Gate checks — blocks formal recommendations on critical anomalies."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from investment_agent.models.domain import (
    AccountType,
    CashBalance,
    DataQualityIssue,
    DataQualityReport,
    DataQualitySeverity,
    DataQualityStatus,
    MarketPrice,
    Position,
    ReconciliationResult,
)


def _easter_sunday(year: int) -> date:
    """Compute Gregorian Easter Sunday using the Anonymous Gregorian algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l_val = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_val) // 451
    month = (h + l_val - 7 * m + 114) // 31
    day = ((h + l_val - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th (1-indexed) occurrence of ``weekday`` (0=Mon..6=Sun) in a month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of ``weekday`` (0=Mon..6=Sun) in a month."""
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def _observed_fixed_holiday(
    year: int,
    month: int,
    day: int,
    *,
    observe_saturday: bool = True,
) -> date | None:
    """Apply NYSE weekend-observance rule (Sat -> Fri if enabled, Sun -> Mon)."""
    dt = date(year, month, day)
    if dt.weekday() == 5:
        return dt - timedelta(days=1) if observe_saturday else None
    if dt.weekday() == 6:
        return dt + timedelta(days=1)
    return dt


def us_market_holidays_for_year(year: int) -> set[date]:
    """Compute standard NYSE market holidays for a given calendar year (zero-dependency)."""
    holidays: set[date] = set()

    # New Year's Day: under NYSE Rule 7.2, if Jan 1 falls on Saturday, Dec 31 is NOT closed
    # because it is the end of the annual accounting period.
    nyd = _observed_fixed_holiday(year, 1, 1, observe_saturday=False)
    if nyd is not None:
        holidays.add(nyd)

    # Martin Luther King, Jr. Day: 3rd Monday in January (observed by NYSE since 1998)
    if year >= 1998:
        holidays.add(_nth_weekday_of_month(year, 1, 0, 3))

    # Washington's Birthday / Presidents' Day: 3rd Monday in February
    holidays.add(_nth_weekday_of_month(year, 2, 0, 3))

    # Good Friday: Friday before Easter Sunday
    holidays.add(_easter_sunday(year) - timedelta(days=2))

    # Memorial Day: last Monday in May
    holidays.add(_last_weekday_of_month(year, 5, 0))

    # Juneteenth National Independence Day: June 19 (observed by NYSE since 2022)
    if year >= 2022:
        juneteenth = _observed_fixed_holiday(year, 6, 19)
        if juneteenth is not None:
            holidays.add(juneteenth)

    # Independence Day: July 4
    july_4 = _observed_fixed_holiday(year, 7, 4)
    if july_4 is not None:
        holidays.add(july_4)

    # Labor Day: 1st Monday in September
    holidays.add(_nth_weekday_of_month(year, 9, 0, 1))

    # Thanksgiving Day: 4th Thursday in November
    holidays.add(_nth_weekday_of_month(year, 11, 3, 4))

    # Christmas Day: December 25
    christmas = _observed_fixed_holiday(year, 12, 25)
    if christmas is not None:
        holidays.add(christmas)

    return holidays


# Compatibility set (2025-2035); trading_days_between computes any year dynamically.
US_MARKET_HOLIDAYS: set[date] = set().union(
    *(us_market_holidays_for_year(yr) for yr in range(2025, 2036))
)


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
    if holidays is not None:
        holiday_set = holidays
    else:
        holiday_set = set().union(
            *(
                us_market_holidays_for_year(yr)
                for yr in range(start_date.year, end_date.year + 1)
            )
        )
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
            is_tax_advantaged = pos.account_type in {
                AccountType.ROTH_IRA,
                AccountType.TRADITIONAL_IRA,
                AccountType.ROLLOVER_IRA,
            }
            is_non_blocking_scope = is_tax_advantaged or pos.broker.value.lower() == "schwab"
            issues.append(
                DataQualityIssue(
                    code="MISSING_COST_BASIS",
                    severity=(
                        DataQualitySeverity.WARNING
                        if is_non_blocking_scope
                        else DataQualitySeverity.CRITICAL
                    ),
                    message=f"Position {pos.symbol} in {pos.account_id} is missing average_cost.",
                    account_id=pos.account_id,
                    symbol=pos.symbol,
                    blocks_recommendations=not is_non_blocking_scope,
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


def find_stale_broker_snapshots(
    broker_basis_dates: dict[str, str],
    *,
    reference_date: date,
    max_age_days: int = 30,
) -> list[tuple[str, date, int]]:
    """Return brokers whose latest position basis date is > ``max_age_days`` behind reference."""
    stale: list[tuple[str, date, int]] = []
    for broker, raw_dt in sorted(broker_basis_dates.items()):
        try:
            basis_day = date.fromisoformat(str(raw_dt)[:10])
        except ValueError:
            continue
        age_days = (reference_date - basis_day).days
        if age_days > max_age_days:
            stale.append((broker, basis_day, age_days))
    return stale
