"""Layer 1 Deterministic PIT Valuation, Capital Efficiency & Shareholder Return Engine."""

from __future__ import annotations

import csv
import io
import math
import time
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from investment_agent.data_sources.sec_edgar import (
    _SEC_FACTS_URL_TMPL,
    SecEdgarClient,
    parse_recent_submissions_12b25,
)
from investment_agent.research.models import (
    AbsoluteSanityMetrics,
    CapitalEfficiencyMetrics,
    GuidanceAndEstimateMetrics,
    MetricPercentileResult,
    PITQuarterlyPoint,
    ResearchPack,
    ShareholderReturnMetrics,
)

_FRED_DGS10_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10"
_US_STATUTORY_TAX_RATE = Decimal("0.21")

# Standard US-GAAP XBRL concept lists (ordered by preference)
_CONCEPT_REVENUE = [
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
]
_CONCEPT_OP_INCOME = [
    "OperatingIncomeLoss",
]
_CONCEPT_NET_INCOME = [
    "NetIncomeLoss",
    "ProfitLoss",
]
_CONCEPT_OCF = [
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
]
_CONCEPT_CAPEX = [
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "PaymentsToAcquireProductiveAssets",
    "CapitalExpendituresIncurredButNotYetPaid",
]
_CONCEPT_SBC = [
    "ShareBasedCompensation",
    "AllocatedShareBasedCompensationExpense",
    "EmployeeServiceShareBasedCompensationNonvestedAwardsTotalCompensationCostNotYetRecognized",
]
_CONCEPT_BUYBACKS = [
    "PaymentsForRepurchaseOfCommonStock",
    "PaymentsForRepurchaseOfEquity",
]
_CONCEPT_DIVIDENDS = [
    "PaymentsOfDividendsCommonStock",
    "PaymentsOfDividends",
    "PaymentsOfOrdinaryDividends",
]
_CONCEPT_EQUITY = [
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
]
_CONCEPT_DEBT = [
    "LongTermDebt",
    "LongTermDebtNoncurrent",
    "DebtAndCapitalLeaseObligations",
    "LongTermDebtAndCapitalLeaseObligations",
]
_CONCEPT_CASH = [
    "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsAndShortTermInvestments",
]
_CONCEPT_DILUTED_SHARES = [
    "WeightedAverageNumberOfDilutedSharesOutstanding",
    "WeightedAverageNumberOfSharesOutstandingBasic",
    "CommonStockSharesOutstanding",
]


def _q2(val: Decimal | None) -> Decimal | None:
    if val is None:
        return None
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _date_to_fiscal_quarter(dt: date) -> str:
    q = ((dt.month - 1) // 3) + 1
    return f"{dt.year}-Q{q}"


def _parse_quarter_key(label: str | None) -> tuple[int, int] | None:
    if not label:
        return None
    cleaned = label.strip().upper()
    if "-Q" not in cleaned:
        return None
    parts = cleaned.split("-Q", 1)
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def _extract_pit_quarterly_flow(
    us_gaap: dict[str, Any],
    concepts: list[str],
    *,
    as_of: date,
    unit_key: str = "USD",
) -> dict[date, tuple[date, Decimal]]:
    """Extract standalone quarterly flow values strictly filed <= as_of.

    Returns ``{fiscal_end: (filed_date, amount)}`` with zero look-ahead bias.
    """
    direct_q: dict[date, tuple[date, Decimal]] = {}
    ytd_by_start: dict[date, dict[date, tuple[date, Decimal]]] = {}

    for concept in concepts:
        node = us_gaap.get(concept)
        if not isinstance(node, dict):
            continue
        for item in node.get("units", {}).get(unit_key, []):
            if item.get("form") not in {"10-K", "10-Q"} or item.get("val") is None:
                continue
            raw_end = item.get("end")
            raw_start = item.get("start")
            raw_filed = item.get("filed")
            if not raw_end or not raw_start or not raw_filed:
                continue
            try:
                end_dt = date.fromisoformat(str(raw_end)[:10])
                start_dt = date.fromisoformat(str(raw_start)[:10])
                filed_dt = date.fromisoformat(str(raw_filed)[:10])
                val = Decimal(str(item["val"]))
            except (ValueError, TypeError):
                continue

            # Strict PIT guard: ignore anything filed after as_of
            if filed_dt > as_of:
                continue

            dur_days = (end_dt - start_dt).days
            if 60 <= dur_days <= 115:
                prev = direct_q.get(end_dt)
                if prev is None or filed_dt < prev[0]:
                    direct_q[end_dt] = (filed_dt, val)
            elif 120 <= dur_days <= 395:
                grp = ytd_by_start.setdefault(start_dt, {})
                prev_ytd = grp.get(end_dt)
                if prev_ytd is None or filed_dt < prev_ytd[0]:
                    grp[end_dt] = (filed_dt, val)

    result: dict[date, tuple[date, Decimal]] = dict(direct_q)
    for _start_dt, period_map in ytd_by_start.items():
        ordered = sorted(period_map.keys())
        for idx, end_dt in enumerate(ordered):
            if end_dt in result:
                continue
            if idx == 0:
                continue
            prev_end = ordered[idx - 1]
            gap = (end_dt - prev_end).days
            if 60 <= gap <= 115:
                cur_filed, cur_val = period_map[end_dt]
                prev_filed, prev_val = period_map[prev_end]
                result[end_dt] = (max(cur_filed, prev_filed), cur_val - prev_val)

    return result


def _extract_pit_instant_or_period_series(
    us_gaap: dict[str, Any],
    concepts: list[str],
    *,
    as_of: date,
    unit_key: str = "USD",
) -> dict[date, tuple[date, Decimal]]:
    """Extract balance-sheet instant or share-count series strictly filed <= as_of."""
    series: dict[date, tuple[date, Decimal]] = {}
    for concept in concepts:
        node = us_gaap.get(concept)
        if not isinstance(node, dict):
            continue
        for item in node.get("units", {}).get(unit_key, []):
            if item.get("form") not in {"10-K", "10-Q"} or item.get("val") is None:
                continue
            raw_end = item.get("end")
            raw_filed = item.get("filed")
            if not raw_end or not raw_filed:
                continue
            try:
                end_dt = date.fromisoformat(str(raw_end)[:10])
                filed_dt = date.fromisoformat(str(raw_filed)[:10])
                val = Decimal(str(item["val"]))
            except (ValueError, TypeError):
                continue
            if filed_dt > as_of:
                continue
            # Keep earliest filing <= as_of to avoid pairing old periods with later prices
            prev = series.get(end_dt)
            if prev is None or filed_dt < prev[0]:
                series[end_dt] = (filed_dt, val)
    return series


def _lookup_pit_price(
    price_history: dict[date, Decimal],
    target_date: date,
    *,
    as_of: date,
) -> Decimal | None:
    """Find first trading-day close on/after ``target_date`` (<= as_of), with 5d prior fallback."""
    if not price_history:
        return None
    for offset in range(0, 8):
        candidate = target_date + timedelta(days=offset)
        if candidate > as_of:
            break
        if candidate in price_history:
            return price_history[candidate]
    for offset in range(1, 6):
        candidate = target_date - timedelta(days=offset)
        if candidate in price_history:
            return price_history[candidate]
    return None


def _lookup_nearest_prior(
    series: dict[date, tuple[date, Decimal]],
    target_end: date,
    *,
    max_gap_days: int = 120,
) -> Decimal | None:
    best_dt: date | None = None
    best_val: Decimal | None = None
    for dt, (_filed, val) in series.items():
        if (
            dt <= target_end
            and (target_end - dt).days <= max_gap_days
            and (best_dt is None or dt > best_dt)
        ):
            best_dt = dt
            best_val = val
    return best_val


def _sum_ttm(
    series: dict[date, tuple[date, Decimal]],
    quarter_ends: list[date],
    idx: int,
) -> tuple[Decimal | None, date | None]:
    """Sum 4 consecutive quarters ending at ``quarter_ends[idx]``."""
    if idx < 3:
        return None, None
    window = quarter_ends[idx - 3 : idx + 1]
    span_days = (window[-1] - window[0]).days
    if not (240 <= span_days <= 320):
        return None, None
    total = Decimal("0")
    latest_filed: date | None = None
    for dt in window:
        entry = series.get(dt)
        if entry is None:
            return None, None
        filed_dt, val = entry
        total += val
        if latest_filed is None or filed_dt > latest_filed:
            latest_filed = filed_dt
    return total, latest_filed


def _compute_percentile(values: list[Decimal], current: Decimal) -> Decimal:
    """Compute empirical percentile rank (0-100) of ``current`` within ``values``."""
    if not values:
        return Decimal("0")
    below_or_eq = sum(1 for v in values if v <= current)
    return _q2((Decimal(below_or_eq) / Decimal(len(values))) * Decimal("100")) or Decimal("0")


def _quantile_value(values: list[Decimal], q: float) -> Decimal | None:
    """Linear-interpolated quantile (0.0 <= q <= 1.0) on sorted values."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return _q2(ordered[0])
    pos = q * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return _q2(ordered[lo])
    frac = Decimal(str(pos - lo))
    interp = ordered[lo] + (ordered[hi] - ordered[lo]) * frac
    return _q2(interp)


def _evaluate_metric_percentile(
    *,
    metric_name: str,
    historical_values: list[Decimal],
    current_value: Decimal | None,
    per_share_base: Decimal | None,
    window_start_quarter: str | None,
) -> MetricPercentileResult:
    """Evaluate dynamic-window percentile, confidence tier, hysteresis, and 4-band prices."""
    valid_hist = [v for v in historical_values if v > Decimal("0")]
    n_quarters = len(valid_hist)

    if current_value is None or current_value <= Decimal("0") or n_quarters == 0:
        return MetricPercentileResult(
            metric=metric_name,
            current_value=_q2(current_value) if current_value is not None else None,
            percentile_num=None,
            percentile_confidence="MISSING",
            window_start_quarter=window_start_quarter,
            window_quarters=n_quarters,
            note="当前盈利/现金流为负或缺少历史有效样本，置信度置 MISSING。",
        )

    pct = _compute_percentile(valid_hist, current_value)
    confidence: str = "HIGH" if n_quarters >= 12 else "LOW"
    median_val = _quantile_value(valid_hist, 0.50)
    mean_val = _q2(sum(valid_hist, Decimal("0")) / Decimal(n_quarters))
    p20 = _quantile_value(valid_hist, 0.20)
    p30 = _quantile_value(valid_hist, 0.30)
    p45 = _quantile_value(valid_hist, 0.45)
    p65 = _quantile_value(valid_hist, 0.65)
    p85 = _quantile_value(valid_hist, 0.85)
    p90 = _quantile_value(valid_hist, 0.90)
    discount_vs_mean = (
        _q2(((current_value - mean_val) / mean_val) * Decimal("100"))
        if mean_val and mean_val > Decimal("0")
        else None
    )
    near_boundary = Decimal("28") <= pct <= Decimal("32")

    def _band_price(mult: Decimal | None) -> Decimal | None:
        if (
            confidence == "HIGH"
            and mult is not None
            and mult > Decimal("0")
            and per_share_base is not None
            and per_share_base > Decimal("0")
        ):
            return _q2(mult * per_share_base)
        return None

    note = ""
    if confidence == "LOW":
        note = f"有效窗口仅 {n_quarters} 季 (<12)，禁止自动亮绿灯。"
    elif near_boundary:
        note = f"分位 {pct}% 落在 28%-32% 防抖带，建议人工复核。"

    return MetricPercentileResult(
        metric=metric_name,
        current_value=_q2(current_value),
        percentile_num=pct,
        percentile_confidence=confidence,  # type: ignore[arg-type]
        window_start_quarter=window_start_quarter,
        window_quarters=n_quarters,
        near_boundary=near_boundary,
        median_value=median_val,
        mean_value=mean_val,
        p20_multiple=p20,
        p30_multiple=p30,
        p45_multiple=p45,
        p65_multiple=p65,
        p85_multiple=p85,
        p90_multiple=p90,
        discount_vs_mean_pct=discount_vs_mean,
        deep_buy_low_price=_band_price(p20),
        buy_zone_price_30pct=_band_price(p30),
        starter_buy_high_price=_band_price(p45),
        fair_value_mid_price=_band_price(median_val),
        fair_value_high_price=_band_price(p65),
        trim_zone_low_price=_band_price(p85),
        trim_zone_high_price=_band_price(p90),
        note=note,
    )


def _estimate_5y_irr_pct(
    anchor: MetricPercentileResult,
    guidance: GuidanceAndEstimateMetrics,
    shareholder: ShareholderReturnMetrics,
    *,
    market_cap: Decimal | None = None,
) -> tuple[Decimal | None, str]:
    """Estimate deterministic 5Y annualized implied return without double-counting buybacks."""
    if anchor.current_value is None or anchor.current_value <= Decimal("0"):
        return None, "缺少正值主判锚倍数，无法测算 5Y 隐含回报。"

    reversion_pct = 0.0
    parts: list[str] = []
    if anchor.median_value is not None and anchor.median_value > Decimal("0"):
        raw_rev = ((float(anchor.median_value) / float(anchor.current_value)) ** 0.2 - 1.0) * 100.0
        reversion_pct = max(-15.0, min(15.0, raw_rev))
        parts.append(f"5Y回归中枢 {reversion_pct:+.2f}%/年")
    else:
        parts.append("缺中位数倍数(回归=0%)")

    has_eps_growth = guidance.implied_eps_growth_pct is not None
    if has_eps_growth:
        growth_pct = max(-10.0, min(15.0, float(guidance.implied_eps_growth_pct)))
        parts.append(f"隐含EPS增速 {growth_pct:+.2f}%/年")
        # Consensus per-share EPS growth already captures buyback share reduction; add dividend only
        div_paid = shareholder.ttm_dividends_paid
        if (
            div_paid is not None
            and div_paid > Decimal("0")
            and market_cap is not None
            and market_cap > Decimal("0")
        ):
            raw_div_y = (float(div_paid) / float(market_cap)) * 100.0
            sh_yield_pct = max(0.0, min(8.0, raw_div_y))
            parts.append(f"股息率 {sh_yield_pct:+.2f}%/年(EPS增速已含回购缩股)")
        else:
            sh_yield_pct = 0.0
            parts.append("缺股息率(0%，EPS增速已含回购缩股)")
    else:
        growth_pct = 5.0
        parts.append("缺EPS增速(保守假设+5.00%/年)")
        if shareholder.net_shareholder_yield_pct is not None:
            sh_yield_pct = max(-5.0, min(8.0, float(shareholder.net_shareholder_yield_pct)))
            parts.append(f"净股东回报率 {sh_yield_pct:+.2f}%/年")
        else:
            sh_yield_pct = 0.0
            parts.append("缺净股东回报率(0%)")

    irr = _q2(Decimal(str(growth_pct + sh_yield_pct + reversion_pct)))
    return irr, f"基于 {anchor.metric}：{' + '.join(parts)}"


def fetch_fred_dgs10(
    *,
    as_of: date | None = None,
    client: httpx.Client | None = None,
) -> Decimal | None:
    """Fetch 10-Year US Treasury Constant Maturity Yield (FRED DGS10) strictly <= as_of."""
    cutoff = as_of or date.today()
    try:
        if client is not None:
            resp = client.get(_FRED_DGS10_URL, timeout=15.0)
        else:
            with httpx.Client(timeout=15.0) as http:
                resp = http.get(_FRED_DGS10_URL)
        resp.raise_for_status()
    except Exception:
        return None

    reader = csv.reader(io.StringIO(resp.text))
    next(reader, None)
    latest_val: Decimal | None = None
    for row in reader:
        if len(row) < 2:
            continue
        raw_dt, raw_val = row[0].strip(), row[1].strip()
        if not raw_val or raw_val == ".":
            continue
        try:
            obs_dt = date.fromisoformat(raw_dt[:10])
            if obs_dt > cutoff:
                continue
            latest_val = Decimal(raw_val)
        except Exception:
            continue
    return _q2(latest_val)


def fetch_yfinance_research_inputs(
    symbol: str,
    *,
    as_of: date,
) -> tuple[dict[date, Decimal], Decimal | None, GuidanceAndEstimateMetrics]:
    """Fetch 10Y daily close history (<= as_of) and Forward PE / surprise estimates via yfinance."""
    import yfinance as yf

    ticker = yf.Ticker(symbol.upper())
    price_history: dict[date, Decimal] = {}
    current_price: Decimal | None = None

    start_dt = as_of - timedelta(days=365 * 11)
    end_dt = as_of + timedelta(days=2)
    for attempt in range(2):
        try:
            hist = ticker.history(
                start=start_dt.isoformat(),
                end=end_dt.isoformat(),
                auto_adjust=False,
            )
            if hist is not None and not hist.empty:
                for ts, row in hist.iterrows():
                    dt = ts.date()
                    if dt > as_of:
                        continue
                    close_val = row.get("Close")
                    if close_val is not None and not math.isnan(float(close_val)):
                        dec = _q2(Decimal(str(float(close_val))))
                        if dec is not None and dec > Decimal("0"):
                            price_history[dt] = dec
                if price_history:
                    latest_dt = max(price_history.keys())
                    current_price = price_history[latest_dt]
                    break
        except Exception:
            pass
        if attempt == 0 and not price_history:
            time.sleep(1.0)

    guidance = GuidanceAndEstimateMetrics()
    try:
        info = ticker.info or {}
        fwd_pe = info.get("forwardPE")
        fwd_eps = info.get("forwardEps")
        trail_eps = info.get("trailingEps")
        target_mean = info.get("targetMeanPrice")

        def _opt_dec(v: Any) -> Decimal | None:
            if v is None:
                return None
            try:
                f = float(v)
                if math.isnan(f) or math.isinf(f):
                    return None
                return _q2(Decimal(str(f)))
            except Exception:
                return None

        fwd_pe_d = _opt_dec(fwd_pe)
        fwd_eps_d = _opt_dec(fwd_eps)
        trail_eps_d = _opt_dec(trail_eps)
        target_d = _opt_dec(target_mean)

        implied_growth: Decimal | None = None
        if fwd_eps_d is not None and trail_eps_d is not None and trail_eps_d > Decimal("0"):
            implied_growth = _q2(((fwd_eps_d - trail_eps_d) / trail_eps_d) * Decimal("100"))

        surprises: list[dict[str, str | float | None]] = []
        try:
            eh = getattr(ticker, "earnings_history", None)
            if eh is not None and not eh.empty:
                for idx_dt, row in eh.tail(4).iterrows():
                    s_pct = row.get("surprisePercent")
                    surprises.append(
                        {
                            "period": str(idx_dt)[:10],
                            "eps_estimate": (
                                round(float(row["epsEstimate"]), 3)
                                if row.get("epsEstimate") is not None
                                and not math.isnan(float(row["epsEstimate"]))
                                else None
                            ),
                            "eps_actual": (
                                round(float(row["epsActual"]), 3)
                                if row.get("epsActual") is not None
                                and not math.isnan(float(row["epsActual"]))
                                else None
                            ),
                            "surprise_pct": (
                                round(float(s_pct) * 100.0, 2)
                                if s_pct is not None and not math.isnan(float(s_pct))
                                else None
                            ),
                        }
                    )
        except Exception:
            pass

        rev_trend: str = "UNKNOWN"
        try:
            et = getattr(ticker, "eps_trend", None)
            if (
                et is not None
                and not et.empty
                and "current" in et.columns
                and "30daysAgo" in et.columns
            ):
                cur_est = float(et["current"].iloc[0])
                ago_est = float(et["30daysAgo"].iloc[0])
                if not math.isnan(cur_est) and not math.isnan(ago_est) and abs(ago_est) > 1e-6:
                    delta_pct = (cur_est - ago_est) / abs(ago_est) * 100.0
                    if delta_pct >= 1.5:
                        rev_trend = "UP"
                    elif delta_pct <= -1.5:
                        rev_trend = "DOWN"
                    else:
                        rev_trend = "FLAT"
        except Exception:
            pass

        suggested_guidance = "MISSING"
        if rev_trend == "UP":
            suggested_guidance = "RAISED"
        elif rev_trend == "DOWN":
            suggested_guidance = "CUT"
        elif rev_trend == "FLAT":
            suggested_guidance = "INLINE"

        guidance = GuidanceAndEstimateMetrics(
            forward_pe=fwd_pe_d,
            forward_eps=fwd_eps_d,
            trailing_eps=trail_eps_d,
            implied_eps_growth_pct=implied_growth,
            analyst_target_mean=target_d,
            recent_eps_surprises_pct=surprises,
            eps_revision_trend=rev_trend,  # type: ignore[arg-type]
            suggested_guidance_trend=suggested_guidance,  # type: ignore[arg-type]
            note=(
                "yfinance 预期与惊喜仅供交叉校验，"
                "最终 guidance_trend 须以最新 8-K/10-Q 管理层指引为准。"
            ),
        )
    except Exception as exc:
        guidance = GuidanceAndEstimateMetrics(note=f"yfinance 预期抓取失败: {exc}")

    return price_history, current_price, guidance


def build_research_pack_from_payloads(
    ticker: str,
    facts_payload: dict[str, Any],
    *,
    as_of: date,
    price_history: dict[date, Decimal],
    current_price: Decimal | None = None,
    submissions_payload: dict[str, Any] | None = None,
    guidance_metrics: GuidanceAndEstimateMetrics | None = None,
    risk_free_10y_yield_pct: Decimal | None = None,
    cik: str | None = None,
    window_start: str | None = None,
) -> ResearchPack:
    """Pure deterministic PIT research engine on pre-fetched payloads (offline testable)."""
    sym = ticker.strip().upper()
    us_gaap = facts_payload.get("facts", {}).get("us-gaap", {})
    warnings: list[str] = []

    if not us_gaap:
        warnings.append("SEC EDGAR us-gaap XBRL 数据为空。")

    # 1. Extract strictly PIT quarterly flow series (filed <= as_of)
    rev_q = _extract_pit_quarterly_flow(us_gaap, _CONCEPT_REVENUE, as_of=as_of)
    opinc_q = _extract_pit_quarterly_flow(us_gaap, _CONCEPT_OP_INCOME, as_of=as_of)
    ni_q = _extract_pit_quarterly_flow(us_gaap, _CONCEPT_NET_INCOME, as_of=as_of)
    ocf_q = _extract_pit_quarterly_flow(us_gaap, _CONCEPT_OCF, as_of=as_of)
    capex_q = _extract_pit_quarterly_flow(us_gaap, _CONCEPT_CAPEX, as_of=as_of)
    sbc_q = _extract_pit_quarterly_flow(us_gaap, _CONCEPT_SBC, as_of=as_of)
    buyback_q = _extract_pit_quarterly_flow(us_gaap, _CONCEPT_BUYBACKS, as_of=as_of)
    div_q = _extract_pit_quarterly_flow(us_gaap, _CONCEPT_DIVIDENDS, as_of=as_of)

    # 2. Extract strictly PIT balance-sheet & diluted share series (filed <= as_of)
    equity_s = _extract_pit_instant_or_period_series(us_gaap, _CONCEPT_EQUITY, as_of=as_of)
    debt_s = _extract_pit_instant_or_period_series(us_gaap, _CONCEPT_DEBT, as_of=as_of)
    cash_s = _extract_pit_instant_or_period_series(us_gaap, _CONCEPT_CASH, as_of=as_of)
    shares_s = _extract_pit_instant_or_period_series(
        us_gaap, _CONCEPT_DILUTED_SHARES, as_of=as_of, unit_key="shares"
    )

    # 3. Build unified sorted quarter calendar from core flow series
    all_ends = sorted(set(rev_q.keys()) | set(ni_q.keys()) | set(ocf_q.keys()))
    cutoff_10y = as_of - timedelta(days=365 * 11)
    all_ends = [dt for dt in all_ends if dt >= cutoff_10y]

    pit_points: list[PITQuarterlyPoint] = []
    roe_history: dict[str, Decimal] = {}
    roic_history: dict[str, Decimal] = {}
    op_margin_series: list[Decimal] = []

    for idx, q_end in enumerate(all_ends):
        ttm_rev, f_rev = _sum_ttm(rev_q, all_ends, idx)
        ttm_opinc, f_op = _sum_ttm(opinc_q, all_ends, idx)
        ttm_ni, f_ni = _sum_ttm(ni_q, all_ends, idx)
        ttm_ocf, f_ocf = _sum_ttm(ocf_q, all_ends, idx)
        ttm_capex, f_cap = _sum_ttm(capex_q, all_ends, idx)
        ttm_sbc, _ = _sum_ttm(sbc_q, all_ends, idx)
        ttm_buybacks, _ = _sum_ttm(buyback_q, all_ends, idx)
        ttm_div, _ = _sum_ttm(div_q, all_ends, idx)

        filed_candidates = [d for d in (f_rev, f_op, f_ni, f_ocf, f_cap) if d is not None]
        if not filed_candidates:
            continue
        filed_dt = max(filed_candidates)
        if filed_dt > as_of:
            continue

        ttm_fcf: Decimal | None = None
        if ttm_ocf is not None:
            cap_abs = abs(ttm_capex) if ttm_capex is not None else Decimal("0")
            ttm_fcf = ttm_ocf - cap_abs

        ttm_true_fcf: Decimal | None = None
        if ttm_fcf is not None:
            sbc_abs = abs(ttm_sbc) if ttm_sbc is not None else Decimal("0")
            ttm_true_fcf = ttm_fcf - sbc_abs

        shares = _lookup_nearest_prior(shares_s, q_end)
        # Guard against SEC XBRL filers (e.g. MCD) that report share counts in millions
        # (e.g. 711.0 instead of 711,000,000) while financial amounts are in raw USD.
        if (
            shares is not None
            and Decimal("0") < shares < Decimal("100000")
            and ttm_rev is not None
            and ttm_rev >= Decimal("50000000")
        ):
            shares = shares * Decimal("1000000")
        price_on_filed = _lookup_pit_price(price_history, filed_dt, as_of=as_of)
        mkt_cap = (
            price_on_filed * shares
            if price_on_filed is not None and shares is not None and shares > Decimal("0")
            else None
        )

        op_margin = (
            _q2((ttm_opinc / ttm_rev) * Decimal("100"))
            if ttm_opinc is not None and ttm_rev is not None and ttm_rev > Decimal("0")
            else None
        )
        if op_margin is not None:
            op_margin_series.append(op_margin)

        ttm_pe = (
            _q2(mkt_cap / ttm_ni)
            if mkt_cap is not None and ttm_ni is not None and ttm_ni > Decimal("0")
            else None
        )
        ttm_p_fcf = (
            _q2(mkt_cap / ttm_fcf)
            if mkt_cap is not None and ttm_fcf is not None and ttm_fcf > Decimal("0")
            else None
        )
        ttm_p_true_fcf = (
            _q2(mkt_cap / ttm_true_fcf)
            if mkt_cap is not None and ttm_true_fcf is not None and ttm_true_fcf > Decimal("0")
            else None
        )

        fq_label = _date_to_fiscal_quarter(q_end)
        # Capital efficiency per quarter (record yearly snapshots on Q4 or latest)
        eq_val = _lookup_nearest_prior(equity_s, q_end)
        debt_val = _lookup_nearest_prior(debt_s, q_end) or Decimal("0")
        cash_val = _lookup_nearest_prior(cash_s, q_end) or Decimal("0")
        if eq_val is not None and eq_val > Decimal("0") and ttm_ni is not None:
            roe_val = _q2((ttm_ni / eq_val) * Decimal("100"))
            if roe_val is not None:
                roe_history[str(q_end.year)] = roe_val
        if eq_val is not None and ttm_opinc is not None:
            invested_capital = eq_val + debt_val - cash_val
            if invested_capital > Decimal("0"):
                nopat = ttm_opinc * (Decimal("1") - _US_STATUTORY_TAX_RATE)
                roic_val = _q2((nopat / invested_capital) * Decimal("100"))
                if roic_val is not None:
                    roic_history[str(q_end.year)] = roic_val

        pit_points.append(
            PITQuarterlyPoint(
                fiscal_end=q_end,
                filed_date=filed_dt,
                fiscal_quarter=fq_label,
                price_on_filed=price_on_filed,
                diluted_shares=shares,
                market_cap_on_filed=_q2(mkt_cap),
                ttm_revenue=ttm_rev,
                ttm_operating_income=ttm_opinc,
                ttm_net_income=ttm_ni,
                ttm_ocf=ttm_ocf,
                ttm_capex=abs(ttm_capex) if ttm_capex is not None else None,
                ttm_fcf=ttm_fcf,
                ttm_sbc=abs(ttm_sbc) if ttm_sbc is not None else None,
                ttm_true_fcf=ttm_true_fcf,
                ttm_buybacks=abs(ttm_buybacks) if ttm_buybacks is not None else None,
                ttm_dividends=abs(ttm_div) if ttm_div is not None else None,
                operating_margin_pct=op_margin,
                ttm_pe=ttm_pe,
                ttm_p_fcf=ttm_p_fcf,
                ttm_p_true_fcf=ttm_p_true_fcf,
            )
        )

    # Resolve current price
    resolved_price = current_price
    if resolved_price is None and price_history:
        valid_dates = [d for d in price_history if d <= as_of]
        if valid_dates:
            resolved_price = price_history[max(valid_dates)]

    latest_pt = pit_points[-1] if pit_points else None
    latest_shares = latest_pt.diluted_shares if latest_pt else None
    current_mkt_cap = (
        resolved_price * latest_shares
        if resolved_price is not None and latest_shares is not None and latest_shares > Decimal("0")
        else None
    )

    # Apply dynamic window slicing if requested
    window_key = _parse_quarter_key(window_start)
    if window_key is not None:
        window_points = [
            pt
            for pt in pit_points
            if (_parse_quarter_key(pt.fiscal_quarter) or (0, 0)) >= window_key
        ]
        eff_window_start = window_start.strip().upper() if window_start else None
    else:
        window_points = pit_points[-40:]
        eff_window_start = window_points[0].fiscal_quarter if window_points else None

    # Compute current valuation multiples using current_price & latest TTM fundamentals
    cur_pe: Decimal | None = None
    cur_p_fcf: Decimal | None = None
    cur_p_true_fcf: Decimal | None = None
    eps_ttm: Decimal | None = None
    fcf_ps: Decimal | None = None
    true_fcf_ps: Decimal | None = None

    if latest_pt is not None and latest_shares and latest_shares > Decimal("0"):
        if latest_pt.ttm_net_income is not None and latest_pt.ttm_net_income > Decimal("0"):
            eps_ttm = latest_pt.ttm_net_income / latest_shares
            if resolved_price is not None:
                cur_pe = resolved_price / eps_ttm
        if latest_pt.ttm_fcf is not None and latest_pt.ttm_fcf > Decimal("0"):
            fcf_ps = latest_pt.ttm_fcf / latest_shares
            if resolved_price is not None:
                cur_p_fcf = resolved_price / fcf_ps
        if latest_pt.ttm_true_fcf is not None and latest_pt.ttm_true_fcf > Decimal("0"):
            true_fcf_ps = latest_pt.ttm_true_fcf / latest_shares
            if resolved_price is not None:
                cur_p_true_fcf = resolved_price / true_fcf_ps

    ttm_pe_res = _evaluate_metric_percentile(
        metric_name="TTM P/E",
        historical_values=[pt.ttm_pe for pt in window_points if pt.ttm_pe is not None],
        current_value=cur_pe,
        per_share_base=eps_ttm,
        window_start_quarter=eff_window_start,
    )
    p_fcf_res = _evaluate_metric_percentile(
        metric_name="P/FCF",
        historical_values=[pt.ttm_p_fcf for pt in window_points if pt.ttm_p_fcf is not None],
        current_value=cur_p_fcf,
        per_share_base=fcf_ps,
        window_start_quarter=eff_window_start,
    )
    p_true_fcf_res = _evaluate_metric_percentile(
        metric_name="P/True FCF (FCF-SBC)",
        historical_values=[
            pt.ttm_p_true_fcf for pt in window_points if pt.ttm_p_true_fcf is not None
        ],
        current_value=cur_p_true_fcf,
        per_share_base=true_fcf_ps,
        window_start_quarter=eff_window_start,
    )

    # Pillar 1: Capital efficiency & cyclical margin peak check
    latest_op_margin = latest_pt.operating_margin_pct if latest_pt else None
    op_margin_pct_rank = (
        _compute_percentile(op_margin_series[-40:], latest_op_margin)
        if latest_op_margin is not None and op_margin_series
        else None
    )
    cyclical_peak = bool(op_margin_pct_rank is not None and op_margin_pct_rank >= Decimal("80"))
    latest_roe: Decimal | None = None
    latest_roic: Decimal | None = None
    latest_eq_negative = False
    if latest_pt is not None:
        l_eq = _lookup_nearest_prior(equity_s, latest_pt.fiscal_end)
        l_debt = _lookup_nearest_prior(debt_s, latest_pt.fiscal_end) or Decimal("0")
        l_cash = _lookup_nearest_prior(cash_s, latest_pt.fiscal_end) or Decimal("0")
        if l_eq is not None and l_eq <= Decimal("0"):
            latest_eq_negative = True
            latest_roe = None
        elif l_eq is not None and l_eq > Decimal("0") and latest_pt.ttm_net_income is not None:
            latest_roe = _q2((latest_pt.ttm_net_income / l_eq) * Decimal("100"))
        if l_eq is not None and latest_pt.ttm_operating_income is not None:
            l_ic = l_eq + l_debt - l_cash
            if l_ic > Decimal("0"):
                l_nopat = latest_pt.ttm_operating_income * (Decimal("1") - _US_STATUTORY_TAX_RATE)
                latest_roic = _q2((l_nopat / l_ic) * Decimal("100"))

    cap_note_parts: list[str] = []
    if latest_roic is not None:
        if latest_roic >= Decimal("15"):
            cap_note_parts.append(f"高资本效率 (ROIC {latest_roic}%)")
        elif latest_roic < Decimal("10"):
            cap_note_parts.append(f"低资本回报警示 (ROIC {latest_roic}% < 10%)")
    if latest_eq_negative:
        cap_note_parts.append("净资产为负（大额回购/高杠杆，ROE 不适用，改看 ROIC）")
    if cyclical_peak:
        cap_note_parts.append(
            f"营业利润率处于 10Y 高位 ({op_margin_pct_rank}% 分位)，严防低 PE 周期顶"
        )

    capital_efficiency = CapitalEfficiencyMetrics(
        roe_ttm_pct=latest_roe,
        roic_ttm_pct=latest_roic,
        roe_history_pct=dict(list(roe_history.items())[-10:]),
        roic_history_pct=dict(list(roic_history.items())[-10:]),
        operating_margin_ttm_pct=latest_op_margin,
        operating_margin_10y_percentile=op_margin_pct_rank,
        cyclical_peak_warning=cyclical_peak,
        capital_efficiency_note="；".join(cap_note_parts),
    )

    # Pillar 3: Shareholder Return, SBC, True Buyback & Share Count trend
    ttm_ocf = latest_pt.ttm_ocf if latest_pt else None
    ttm_capex = latest_pt.ttm_capex if latest_pt else None
    ttm_fcf = latest_pt.ttm_fcf if latest_pt else None
    ttm_sbc = latest_pt.ttm_sbc if latest_pt else None
    ttm_true_fcf = latest_pt.ttm_true_fcf if latest_pt else None
    ttm_buybacks = latest_pt.ttm_buybacks if latest_pt else None
    ttm_div = latest_pt.ttm_dividends if latest_pt else None

    sbc_pct_of_fcf: Decimal | None = None
    if ttm_sbc is not None and ttm_fcf is not None and ttm_fcf > Decimal("0"):
        sbc_pct_of_fcf = _q2((ttm_sbc / ttm_fcf) * Decimal("100"))

    ttm_true_buybacks: Decimal | None = None
    if ttm_buybacks is not None or ttm_sbc is not None:
        ttm_true_buybacks = (ttm_buybacks or Decimal("0")) - (ttm_sbc or Decimal("0"))

    net_sh_yield: Decimal | None = None
    if current_mkt_cap and current_mkt_cap > Decimal("0"):
        total_net_return = (ttm_true_buybacks or Decimal("0")) + (ttm_div or Decimal("0"))
        net_sh_yield = _q2((total_net_return / current_mkt_cap) * Decimal("100"))

    # Share count 3Y (~12 quarters) and 5Y (~20 quarters) change
    share_pts = [(pt.fiscal_end, pt.diluted_shares) for pt in pit_points if pt.diluted_shares]
    net_share_3y: Decimal | None = None
    cagr_3y: Decimal | None = None
    net_share_5y: Decimal | None = None
    if len(share_pts) >= 5 and latest_shares and latest_shares > Decimal("0"):
        latest_end = share_pts[-1][0]
        # Find closest point ~3Y ago (2.5Y - 3.5Y)
        target_3y = latest_end - timedelta(days=365 * 3)
        cand_3y = min(share_pts[:-1], key=lambda x: abs((x[0] - target_3y).days))
        if abs((cand_3y[0] - target_3y).days) <= 210 and cand_3y[1] > Decimal("0"):
            ratio_3y = float(latest_shares / cand_3y[1])
            years_3y = max((latest_end - cand_3y[0]).days / 365.25, 1.0)
            net_share_3y = _q2(Decimal(str((ratio_3y - 1.0) * 100.0)))
            cagr_3y = _q2(Decimal(str(((ratio_3y ** (1.0 / years_3y)) - 1.0) * 100.0)))
        target_5y = latest_end - timedelta(days=365 * 5)
        cand_5y = min(share_pts[:-1], key=lambda x: abs((x[0] - target_5y).days))
        if abs((cand_5y[0] - target_5y).days) <= 240 and cand_5y[1] > Decimal("0"):
            ratio_5y = float(latest_shares / cand_5y[1])
            net_share_5y = _q2(Decimal(str((ratio_5y - 1.0) * 100.0)))

    dilution_status: str = "UNKNOWN"
    if net_share_3y is not None:
        if net_share_3y <= Decimal("-1.0"):
            dilution_status = "SHRINKING"
        elif net_share_3y >= Decimal("1.5"):
            dilution_status = "DILUTING"
        else:
            dilution_status = "FLAT"

    cf_tag: str = "UNKNOWN"
    if ttm_ocf is not None:
        if ttm_ocf <= Decimal("0"):
            cf_tag = "OCF_DETERIORATING"
        elif ttm_fcf is not None and ttm_fcf <= Decimal("0"):
            cf_tag = "EXPANSION_CAPEX_WATCH"
        elif (sbc_pct_of_fcf is not None and sbc_pct_of_fcf >= Decimal("35")) or (
            ttm_true_fcf is not None and ttm_true_fcf <= Decimal("0")
        ):
            cf_tag = "SBC_HEAVY_DILUTION"
        else:
            cf_tag = "HEALTHY"

    shareholder_return = ShareholderReturnMetrics(
        ttm_ocf=ttm_ocf,
        ttm_capex=ttm_capex,
        ttm_fcf=ttm_fcf,
        ttm_sbc=ttm_sbc,
        ttm_true_fcf=ttm_true_fcf,
        sbc_pct_of_fcf=sbc_pct_of_fcf,
        ttm_gross_buybacks=ttm_buybacks,
        ttm_true_buybacks=ttm_true_buybacks,
        ttm_dividends_paid=ttm_div,
        net_shareholder_yield_pct=net_sh_yield,
        diluted_shares_latest=latest_shares,
        net_share_change_3y_pct=net_share_3y,
        share_count_3y_cagr_pct=cagr_3y,
        net_share_change_5y_pct=net_share_5y,
        dilution_status=dilution_status,  # type: ignore[arg-type]
        cash_flow_health_tag=cf_tag,  # type: ignore[arg-type]
    )

    # Absolute sanity check vs 10Y US Treasury
    ey_pct = _q2(Decimal("100") / cur_pe) if cur_pe and cur_pe > Decimal("0") else None
    fcf_y_pct = _q2(Decimal("100") / cur_p_fcf) if cur_p_fcf and cur_p_fcf > Decimal("0") else None
    true_fcf_y_pct = (
        _q2(Decimal("100") / cur_p_true_fcf)
        if cur_p_true_fcf and cur_p_true_fcf > Decimal("0")
        else None
    )
    anchor_yield = true_fcf_y_pct or fcf_y_pct or ey_pct
    spread_10y = (
        _q2(anchor_yield - risk_free_10y_yield_pct)
        if anchor_yield is not None and risk_free_10y_yield_pct is not None
        else None
    )
    abs_passed = True
    abs_note = ""
    if spread_10y is not None and spread_10y < Decimal("-2.50"):
        abs_passed = False
        abs_note = (
            f"真实收益率 ({anchor_yield}%) 显著低于 10Y 美债 "
            f"({risk_free_10y_yield_pct}%) 超过 2.5pp，"
            "隐含极高长期增速假设，需严格核验成长确定性。"
        )
    elif spread_10y is not None:
        abs_note = (
            f"锚定收益率 {anchor_yield}% vs 10Y 美债 {risk_free_10y_yield_pct}% "
            f"(利差 {spread_10y:+}pp)。"
        )

    irr_anchor = (
        p_fcf_res
        if p_fcf_res.current_value and p_fcf_res.current_value > Decimal("0")
        else (
            p_true_fcf_res
            if p_true_fcf_res.current_value and p_true_fcf_res.current_value > Decimal("0")
            else ttm_pe_res
        )
    )
    resolved_guidance = guidance_metrics or GuidanceAndEstimateMetrics()
    est_5y_irr, irr_assump = _estimate_5y_irr_pct(
        irr_anchor,
        resolved_guidance,
        shareholder_return,
        market_cap=current_mkt_cap,
    )

    absolute_sanity = AbsoluteSanityMetrics(
        risk_free_10y_yield_pct=risk_free_10y_yield_pct,
        earnings_yield_pct=ey_pct,
        fcf_yield_pct=fcf_y_pct,
        true_fcf_yield_pct=true_fcf_y_pct,
        spread_vs_10y_pct=spread_10y,
        estimated_5y_irr_pct=est_5y_irr,
        irr_assumptions=irr_assump,
        absolute_sanity_passed=abs_passed,
        note=abs_note,
    )

    # Form 12b-25 check strictly <= as_of
    alerts_12b25 = (
        parse_recent_submissions_12b25(submissions_payload, reference_date=as_of)
        if submissions_payload
        else []
    )
    hard_flags: list[str] = []
    if cf_tag == "OCF_DETERIORATING":
        hard_flags.append("TTM 经营现金流 (OCF) 为负，存在造血恶化风险。")
    if (
        dilution_status == "DILUTING"
        and sbc_pct_of_fcf is not None
        and sbc_pct_of_fcf >= Decimal("35")
    ):
        hard_flags.append(
            f"高 SBC 稀释警示：SBC 占 FCF {sbc_pct_of_fcf}%，3 年总股本变动 {net_share_3y:+}%。"
        )

    return ResearchPack(
        ticker=sym,
        cik=cik,
        as_of=as_of,
        current_price=_q2(resolved_price),
        market_cap=_q2(current_mkt_cap),
        latest_filing_form="10-K/10-Q" if latest_pt else None,
        latest_filed_date=latest_pt.filed_date if latest_pt else None,
        latest_fiscal_end=latest_pt.fiscal_end if latest_pt else None,
        has_12b25_late_filing=bool(alerts_12b25),
        form_12b25_alerts=alerts_12b25,
        hard_red_flags=hard_flags,
        ttm_pe_valuation=ttm_pe_res,
        p_fcf_valuation=p_fcf_res,
        p_true_fcf_valuation=p_true_fcf_res,
        capital_efficiency=capital_efficiency,
        shareholder_return=shareholder_return,
        guidance_and_estimates=resolved_guidance,
        absolute_sanity=absolute_sanity,
        pit_history_quarters=len(pit_points),
        pit_recent_points=pit_points[-8:],
        data_warnings=warnings,
    )


def fetch_and_build_research_pack(
    ticker: str,
    *,
    as_of: date | None = None,
    window_start: str | None = None,
    sec_client: SecEdgarClient | None = None,
) -> ResearchPack:
    """Fetch live SEC EDGAR + yfinance + FRED DGS10 data and build a PIT ResearchPack."""
    ref_date = as_of or date.today()
    sym = ticker.strip().upper()
    client = sec_client or SecEdgarClient()

    cik = client.lookup_cik(sym)
    facts_payload: dict[str, Any] = {}
    submissions_payload: dict[str, Any] | None = None
    if cik:
        facts_url = _SEC_FACTS_URL_TMPL.format(cik=cik)
        facts_payload = client._get_json(facts_url, timeout=25.0)
        try:
            sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
            submissions_payload = client._get_json(sub_url, timeout=15.0)
        except Exception:
            submissions_payload = None

    price_history, current_price, guidance = fetch_yfinance_research_inputs(sym, as_of=ref_date)
    dgs10 = fetch_fred_dgs10(as_of=ref_date)

    return build_research_pack_from_payloads(
        sym,
        facts_payload,
        as_of=ref_date,
        price_history=price_history,
        current_price=current_price,
        submissions_payload=submissions_payload,
        guidance_metrics=guidance,
        risk_free_10y_yield_pct=dgs10,
        cik=cik,
        window_start=window_start,
    )


def format_research_pack_markdown(pack: ResearchPack) -> str:
    """Render a compact Markdown executive summary of a PIT ResearchPack."""
    ge = pack.guidance_and_estimates
    sr = pack.shareholder_return
    ce = pack.capital_efficiency
    lines = [
        f"# PIT Research Pack — {pack.ticker} (as_of: {pack.as_of.isoformat()})",
        "",
        f"- **Current Price**: `${pack.current_price}` | **Market Cap**: `${pack.market_cap}` | "
        f"**Latest Filed**: `{pack.latest_filed_date}` | "
        f"**PIT Quarters**: `{pack.pit_history_quarters}`",
        f"- **SEC Form 12b-25**: `{'ALERT' if pack.has_12b25_late_filing else 'CLEAN'}`",
        "",
        "## 1. 估值与历史分位（铁律 1：Forward PE + FCF + ROE/ROIC）",
        "| 指标 | 当前值 | 窗口分位 | 置信度 | 30%分位买入价 | 窗口均值 | 备注 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for m in (pack.ttm_pe_valuation, pack.p_fcf_valuation, pack.p_true_fcf_valuation):
        lines.append(
            f"| {m.metric} | {m.current_value} | {m.percentile_num}% | "
            f"{m.percentile_confidence} | {m.buy_zone_price_30pct} | {m.mean_value} | {m.note} |"
        )
    lines.extend(
        [
            "",
            "### 四档动态窗口价格带（PRD v1.8，仅 HIGH 置信反推）",
            "| 指标 | 深买 (P20–P30) | 合理建仓 (P30–P45) | 公允中枢 (P50–P65) | "
            "泡沫止盈 (P85–P90) |",
            "| :--- | :---: | :---: | :---: | :---: |",
        ]
    )
    for m in (pack.ttm_pe_valuation, pack.p_fcf_valuation, pack.p_true_fcf_valuation):
        deep_s = (
            f"${m.deep_buy_low_price}–${m.buy_zone_price_30pct}"
            if m.deep_buy_low_price is not None and m.buy_zone_price_30pct is not None
            else "N/A"
        )
        start_s = (
            f"${m.buy_zone_price_30pct}–${m.starter_buy_high_price}"
            if m.buy_zone_price_30pct is not None and m.starter_buy_high_price is not None
            else "N/A"
        )
        fair_s = (
            f"${m.fair_value_mid_price}–${m.fair_value_high_price}"
            if m.fair_value_mid_price is not None and m.fair_value_high_price is not None
            else "N/A"
        )
        trim_s = (
            f"${m.trim_zone_low_price}–${m.trim_zone_high_price}"
            if m.trim_zone_low_price is not None and m.trim_zone_high_price is not None
            else "N/A"
        )
        lines.append(f"| {m.metric} | {deep_s} | {start_s} | {fair_s} | {trim_s} |")
    lines.extend(
        [
            "",
            f"- **Forward P/E**: `{ge.forward_pe}` | "
            f"**Forward EPS**: `{ge.forward_eps}` | "
            f"**Implied EPS Growth**: `{ge.implied_eps_growth_pct}%`",
            f"- **ROE (TTM)**: `{ce.roe_ttm_pct}%` | **ROIC (TTM)**: `{ce.roic_ttm_pct}%` | "
            f"**Operating Margin**: `{ce.operating_margin_ttm_pct}%` "
            f"(10Y 分位 `{ce.operating_margin_10y_percentile}%`, "
            f"周期顶警告=`{ce.cyclical_peak_warning}`)",
            f"- **10Y 美债机会成本**: {pack.absolute_sanity.note or 'N/A'} "
            f"(passed=`{pack.absolute_sanity.absolute_sanity_passed}`)",
            f"- **5Y 隐含年化回报 (IRR)**: `{pack.absolute_sanity.estimated_5y_irr_pct}%` "
            f"({pack.absolute_sanity.irr_assumptions})",
            "",
            "## 2. 业绩指引与预期趋势（铁律 2：绝不接失速飞刀）",
            f"- **EPS Revision Trend (30d)**: `{ge.eps_revision_trend}` | "
            f"**Suggested Guidance Signal**: `{ge.suggested_guidance_trend}`",
            "",
            "## 3. 真实股东回报与股本变化（铁律 3：Buyback - SBC + 总股本）",
            f"- **TTM OCF**: `{sr.ttm_ocf}` | **TTM FCF**: `{sr.ttm_fcf}` | "
            f"**TTM SBC**: `{sr.ttm_sbc}` ({sr.sbc_pct_of_fcf}% of FCF)",
            f"- **True FCF (FCF - SBC)**: `{sr.ttm_true_fcf}` | "
            f"**True Buyback (Buyback - SBC)**: `{sr.ttm_true_buybacks}` | "
            f"**Net Shareholder Yield**: `{sr.net_shareholder_yield_pct}%`",
            f"- **3Y Diluted Share Change**: `{sr.net_share_change_3y_pct}%` "
            f"(CAGR `{sr.share_count_3y_cagr_pct}%`, status=`{sr.dilution_status}`)",
            f"- **Cash Flow Health Tag**: `{sr.cash_flow_health_tag}`",
        ]
    )
    if pack.hard_red_flags or pack.form_12b25_alerts:
        lines.append("")
        lines.append("## 4. 自动红旗与熔断预警")
        for flag in [*pack.form_12b25_alerts, *pack.hard_red_flags]:
            lines.append(f"- {flag}")
    return "\n".join(lines) + "\n"
