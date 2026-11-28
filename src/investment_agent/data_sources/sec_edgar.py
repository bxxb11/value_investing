"""SEC EDGAR companyfacts parser and HTTP client (compliant User-Agent)."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel

_DEFAULT_USER_AGENT = "PersonalInvestmentAgent/0.1 (contact@example.com)"
_SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
_SEC_FACTS_URL_TMPL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


class FundamentalSummary(BaseModel):
    """Normalized fundamental snapshot extracted from SEC EDGAR XBRL facts."""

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

    rev, rev_end, rev_form, rev_filed = _latest_usd_fact(
        us_gaap,
        ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"],
    )
    ni, ni_end, ni_form, ni_filed = _latest_usd_fact(us_gaap, ["NetIncomeLoss"])
    ocf, _, _, _ = _latest_usd_fact(us_gaap, ["NetCashProvidedByUsedInOperatingActivities"])
    capex, _, _, _ = _latest_usd_fact(
        us_gaap,
        ["PaymentsToAcquirePropertyPlantAndEquipment", "CapitalExpendituresIncurredButNotYetPaid"],
    )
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
    )


class SecEdgarClient:
    """HTTP client for SEC EDGAR ticker->CIK lookup and companyfacts retrieval."""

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

    def lookup_cik(self, symbol: str) -> str | None:
        target = symbol.strip().upper().replace(".", "-")
        if self._client is not None:
            resp = self._client.get(_SEC_TICKERS_URL, headers=self._headers(), timeout=15.0)
        else:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(_SEC_TICKERS_URL, headers=self._headers())
        resp.raise_for_status()
        payload = resp.json()
        for entry in payload.values():
            ticker = str(entry.get("ticker", "")).upper()
            if ticker in {symbol.strip().upper(), target}:
                return str(entry["cik_str"]).zfill(10)
        return None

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

        url = _SEC_FACTS_URL_TMPL.format(cik=resolved_cik)
        if self._client is not None:
            resp = self._client.get(url, headers=self._headers(), timeout=20.0)
        else:
            with httpx.Client(timeout=20.0) as client:
                resp = client.get(url, headers=self._headers())
        resp.raise_for_status()
        return parse_company_facts(
            symbol,
            resp.json(),
            cik=resolved_cik,
            reference_date=reference_date,
        )
