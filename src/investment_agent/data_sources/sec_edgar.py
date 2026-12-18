"""SEC EDGAR companyfacts parser and HTTP client (compliant User-Agent)."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel, Field

_DEFAULT_USER_AGENT = "PersonalInvestmentAgent/0.1 (contact@example.com)"
_SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
_SEC_FACTS_URL_TMPL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
_SEC_SUBMISSIONS_URL_TMPL = "https://data.sec.gov/submissions/CIK{cik}.json"
_FORM_12B25_TYPES = frozenset({"NT 10-K", "NT 10-Q", "NT 10-K/A", "NT 10-Q/A", "NT 20-F", "12B-25"})


class FundamentalSummary(BaseModel):
    """Normalized fundamental snapshot extracted from SEC EDGAR XBRL facts & submissions."""

    symbol: str
    cik: str | None = None
    fiscal_end_date: date | None = None
    revenue: Decimal | None = None
    net_income: Decimal | None = None
    operating_cash_flow: Decimal | None = None
    capex: Decimal | None = None
    free_cash_flow: Decimal | None = None
    total_debt: Decimal | None = None
    cash_and_equivalents: Decimal | None = None
    shares_outstanding: Decimal | None = None
    filing_form: str | None = None
    filed_date: date | None = None
    source: str = "sec_edgar"
    stale: bool = False
    recent_quarterly_fcf: list[Decimal] = Field(default_factory=list)
    consecutive_negative_fcf_quarters: int = 0
    hard_red_flags: list[str] = Field(default_factory=list)
    form_12b25_alerts: list[str] = Field(default_factory=list)
    has_12b25_late_filing: bool = False


def _latest_usd_fact(
    us_gaap: dict[str, Any],
    concepts: list[str],
    unit_key: str = "USD",
) -> tuple[Decimal | None, date | None, str | None, date | None]:
    best: tuple[Decimal | None, date | None, str | None, date | None] = (None, None, None, None)
    for concept in concepts:
        node = us_gaap.get(concept)
        if not isinstance(node, dict):
            continue
        items = node.get("units", {}).get(unit_key, [])
        candidates = [
            item
            for item in items
            if item.get("form") in {"10-K", "10-Q"} and item.get("val") is not None
        ]
        if not candidates:
            continue
        candidates.sort(key=lambda item: (item.get("end", ""), item.get("filed", "")), reverse=True)
        top = candidates[0]
        val = Decimal(str(top["val"]))
        end_dt = date.fromisoformat(top["end"]) if top.get("end") else None
        filed_dt = date.fromisoformat(top["filed"]) if top.get("filed") else None
        form = str(top.get("form")) if top.get("form") else None
        if best[1] is None or (end_dt is not None and end_dt > best[1]):
            best = (val, end_dt, form, filed_dt)
    return best


def _extract_quarterly_series(
    us_gaap: dict[str, Any],
    concepts: list[str],
) -> dict[date, Decimal]:
    """Extract standalone quarterly USD amounts keyed by fiscal period end date."""
    direct_q: dict[date, tuple[date, Decimal]] = {}
    ytd_by_start: dict[date, dict[date, tuple[date, Decimal]]] = {}
    fallback_by_end: dict[date, tuple[date, Decimal]] = {}

    for concept in concepts:
        node = us_gaap.get(concept)
        if not isinstance(node, dict):
            continue
        for item in node.get("units", {}).get("USD", []):
            if item.get("form") not in {"10-K", "10-Q"} or item.get("val") is None:
                continue
            raw_end = item.get("end")
            if not raw_end:
                continue
            try:
                end_dt = date.fromisoformat(str(raw_end)[:10])
                filed_dt = (
                    date.fromisoformat(str(item["filed"])[:10]) if item.get("filed") else end_dt
                )
                val = Decimal(str(item["val"]))
            except (ValueError, TypeError):
                continue

            prev_fb = fallback_by_end.get(end_dt)
            if prev_fb is None or filed_dt > prev_fb[0]:
                fallback_by_end[end_dt] = (filed_dt, val)

            raw_start = item.get("start")
            if not raw_start:
                continue
            try:
                start_dt = date.fromisoformat(str(raw_start)[:10])
            except ValueError:
                continue

            dur_days = (end_dt - start_dt).days
            if 60 <= dur_days <= 115:
                prev_q = direct_q.get(end_dt)
                if prev_q is None or filed_dt > prev_q[0]:
                    direct_q[end_dt] = (filed_dt, val)
            elif 120 <= dur_days <= 395:
                grp = ytd_by_start.setdefault(start_dt, {})
                prev_ytd = grp.get(end_dt)
                if prev_ytd is None or filed_dt > prev_ytd[0]:
                    grp[end_dt] = (filed_dt, val)

    quarterly: dict[date, Decimal] = {end_dt: val for end_dt, (_, val) in direct_q.items()}

    # Derive standalone quarters from YTD entries when direct single-quarter rows omit them
    for start_dt, ends_map in ytd_by_start.items():
        # Include any direct Q1 (~90d) sharing the same fiscal start date
        combined: dict[date, Decimal] = {end_dt: val for end_dt, (_, val) in ends_map.items()}
        for end_dt, (_, val) in direct_q.items():
            if 60 <= (end_dt - start_dt).days <= 115:
                combined.setdefault(end_dt, val)
        sorted_ends = sorted(combined.keys())
        for idx in range(1, len(sorted_ends)):
            prev_end = sorted_ends[idx - 1]
            curr_end = sorted_ends[idx]
            if 60 <= (curr_end - prev_end).days <= 115 and curr_end not in quarterly:
                quarterly[curr_end] = combined[curr_end] - combined[prev_end]

    if quarterly:
        return quarterly
    # Simplified payloads without start dates
    return {end_dt: val for end_dt, (_, val) in fallback_by_end.items()}


def parse_company_facts(
    symbol: str,
    facts_payload: dict[str, Any],
    *,
    cik: str | None = None,
    reference_date: date | None = None,
    max_filing_age_days: int = 180,
) -> FundamentalSummary:
    """Parse SEC EDGAR ``companyfacts`` JSON into a FundamentalSummary."""
    us_gaap = facts_payload.get("facts", {}).get("us-gaap", {})
    dei = facts_payload.get("facts", {}).get("dei", {})

    rev_concepts = [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ]
    ocf_concepts = ["NetCashProvidedByUsedInOperatingActivities"]
    capex_concepts = [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "CapitalExpendituresIncurredButNotYetPaid",
    ]

    rev, rev_end, rev_form, rev_filed = _latest_usd_fact(us_gaap, rev_concepts)
    ni, ni_end, ni_form, ni_filed = _latest_usd_fact(us_gaap, ["NetIncomeLoss"])
    ocf, _, _, _ = _latest_usd_fact(us_gaap, ocf_concepts)
    capex, _, _, _ = _latest_usd_fact(us_gaap, capex_concepts)
    cash, _, _, _ = _latest_usd_fact(
        us_gaap,
        [
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        ],
    )
    debt_lt, _, _, _ = _latest_usd_fact(us_gaap, ["LongTermDebt", "LongTermDebtNoncurrent"])
    shares, _, _, _ = _latest_usd_fact(
        dei, ["EntityCommonStockSharesOutstanding"], unit_key="shares"
    )
    if shares is None:
        shares, _, _, _ = _latest_usd_fact(
            us_gaap, ["CommonStockSharesOutstanding"], unit_key="shares"
        )

    fcf = (ocf - abs(capex)) if (ocf is not None and capex is not None) else None
    fiscal_end = rev_end or ni_end
    filing_form = rev_form or ni_form
    filed_date = rev_filed or ni_filed

    # Quarterly FCF red-flag detection (Code Audit #3)
    ocf_q = _extract_quarterly_series(us_gaap, ocf_concepts)
    capex_q = _extract_quarterly_series(us_gaap, capex_concepts)
    common_ends = sorted(set(ocf_q.keys()) & set(capex_q.keys()), reverse=True)[:4]
    recent_q_fcf = [ocf_q[dt] - abs(capex_q[dt]) for dt in common_ends]
    consec_neg = 0
    for q_fcf in recent_q_fcf:
        if q_fcf < Decimal("0"):
            consec_neg += 1
        else:
            break
    hard_red_flags: list[str] = []
    if consec_neg >= 2:
        vals_str = ", ".join(f"${v:,.0f}" for v in recent_q_fcf[:consec_neg])
        hard_red_flags.append(
            f"Free cash flow negative for {consec_neg} consecutive quarters ({vals_str})"
        )

    ref = reference_date or date.today()
    is_stale = True
    if filed_date is not None:
        is_stale = (ref - filed_date).days > max_filing_age_days

    return FundamentalSummary(
        symbol=symbol.upper(),
        cik=cik,
        fiscal_end_date=fiscal_end,
        revenue=rev,
        net_income=ni,
        operating_cash_flow=ocf,
        capex=capex,
        free_cash_flow=fcf,
        total_debt=debt_lt,
        cash_and_equivalents=cash,
        shares_outstanding=shares,
        filing_form=filing_form,
        filed_date=filed_date,
        source="sec_edgar",
        stale=is_stale,
        recent_quarterly_fcf=recent_q_fcf,
        consecutive_negative_fcf_quarters=consec_neg,
        hard_red_flags=hard_red_flags,
    )


def parse_recent_submissions_12b25(
    submissions_payload: dict[str, Any],
    *,
    reference_date: date | None = None,
    lookback_days: int = 365,
) -> list[str]:
    """Detect recent SEC Form 12b-25 late-filing notices (NT 10-K / NT 10-Q)."""
    recent = submissions_payload.get("filings", {}).get("recent", {})
    forms = recent.get("form") or []
    filing_dates = recent.get("filingDate") or []
    ref = reference_date or date.today()
    alerts: list[str] = []

    for idx, raw_form in enumerate(forms):
        form = str(raw_form or "").strip().upper()
        if form not in _FORM_12B25_TYPES:
            continue
        raw_dt = filing_dates[idx] if idx < len(filing_dates) else ""
        try:
            filed_dt = date.fromisoformat(str(raw_dt)[:10])
        except ValueError:
            continue
        age_days = (ref - filed_dt).days
        if 0 <= age_days <= lookback_days:
            alerts.append(
                f"SEC Form 12b-25 延迟财报披露（{form}，申报日 {filed_dt.isoformat()}，"
                f"距今 {age_days} 天）"
            )
    return alerts


class SecEdgarClient:
    """HTTP client for SEC EDGAR ticker->CIK lookup, companyfacts, and submissions (Form 12b-25)."""

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.user_agent = (
            user_agent or os.environ.get("SEC_EDGAR_USER_AGENT") or _DEFAULT_USER_AGENT
        )
        self._client = client

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": self.user_agent, "Accept": "application/json"}

    def _get_json(self, url: str, timeout: float = 20.0) -> dict[str, Any]:
        if self._client is not None:
            resp = self._client.get(url, headers=self._headers(), timeout=timeout)
        else:
            with httpx.Client(timeout=timeout) as client:
                resp = client.get(url, headers=self._headers())
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    def lookup_cik(self, symbol: str) -> str | None:
        target = symbol.strip().upper().replace(".", "-")
        payload = self._get_json(_SEC_TICKERS_URL, timeout=15.0)
        for entry in payload.values():
            ticker = str(entry.get("ticker", "")).upper()
            if ticker in {symbol.strip().upper(), target}:
                return str(entry["cik_str"]).zfill(10)
        return None

    def fetch_12b25_alerts(
        self,
        cik: str,
        *,
        reference_date: date | None = None,
        lookback_days: int = 365,
    ) -> list[str]:
        """Fetch SEC submissions JSON for ``cik`` and return recent Form 12b-25 alerts."""
        url = _SEC_SUBMISSIONS_URL_TMPL.format(cik=cik.zfill(10))
        payload = self._get_json(url, timeout=15.0)
        return parse_recent_submissions_12b25(
            payload,
            reference_date=reference_date,
            lookback_days=lookback_days,
        )

    def fetch_fundamental_summary(
        self,
        symbol: str,
        *,
        cik: str | None = None,
        reference_date: date | None = None,
    ) -> FundamentalSummary:
        resolved_cik = cik.zfill(10) if cik else self.lookup_cik(symbol)
        if not resolved_cik:
            return FundamentalSummary(symbol=symbol.upper(), stale=True)

        facts_url = _SEC_FACTS_URL_TMPL.format(cik=resolved_cik)
        summary = parse_company_facts(
            symbol,
            self._get_json(facts_url, timeout=20.0),
            cik=resolved_cik,
            reference_date=reference_date,
        )
        try:
            alerts_12b25 = self.fetch_12b25_alerts(resolved_cik, reference_date=reference_date)
        except Exception:
            alerts_12b25 = []
        if alerts_12b25:
            summary = summary.model_copy(
                update={
                    "form_12b25_alerts": alerts_12b25,
                    "has_12b25_late_filing": True,
                }
            )
        return summary
