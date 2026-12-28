"""Tests for Layer 1 PIT valuation harness, SEC slicer, dossier validator, and PDI guardrails."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from investment_agent.cli import main as cli_main
from investment_agent.config.constitution import load_constitution
from investment_agent.knowledge.models import DossierSummary
from investment_agent.knowledge.store import KnowledgeStore
from investment_agent.models.domain import (
    AggregatedPosition,
    AssetType,
    DataQualityReport,
    DataQualityStatus,
    PortfolioSnapshot,
    ReconciliationResult,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import SatelliteGateStatus
from investment_agent.research.filing_slicer import slice_filing_html
from investment_agent.research.pit_engine import (
    build_research_pack_from_payloads,
    format_research_pack_markdown,
)


def _make_synthetic_xbrl_and_prices(
    *,
    num_quarters: int = 20,
    start_year: int = 2021,
    shares_start: int = 100_000_000,
    shares_delta_per_q: int = -400_000,
    sbc_per_q: int = 15_000_000,
    buyback_per_q: int = 50_000_000,
) -> tuple[dict[str, Any], dict[date, Decimal]]:
    """Build synthetic multi-year SEC XBRL companyfacts + daily prices for offline PIT tests."""
    rev_items: list[dict[str, Any]] = []
    opinc_items: list[dict[str, Any]] = []
    ni_items: list[dict[str, Any]] = []
    ocf_items: list[dict[str, Any]] = []
    capex_items: list[dict[str, Any]] = []
    sbc_items: list[dict[str, Any]] = []
    buyback_items: list[dict[str, Any]] = []
    div_items: list[dict[str, Any]] = []
    eq_items: list[dict[str, Any]] = []
    debt_items: list[dict[str, Any]] = []
    cash_items: list[dict[str, Any]] = []
    shares_items: list[dict[str, Any]] = []
    prices: dict[date, Decimal] = {}

    q_ends_md = [(3, 31), (6, 30), (9, 30), (12, 31)]
    for i in range(num_quarters):
        yr = start_year + (i // 4)
        q_idx = i % 4
        m, d = q_ends_md[q_idx]
        end_dt = date(yr, m, d)
        start_dt = end_dt - timedelta(days=89)
        filed_dt = end_dt + timedelta(days=35)
        form = "10-K" if q_idx == 3 else "10-Q"

        base_rev = 500_000_000 + i * 10_000_000
        op_inc = int(base_rev * (0.20 + 0.005 * i))  # rising margin for cyclical check
        net_inc = int(op_inc * 0.80)
        ocf = int(net_inc * 1.25)
        capex = int(base_rev * 0.04)
        shares = shares_start + i * shares_delta_per_q

        s_iso = start_dt.isoformat()
        e_iso = end_dt.isoformat()
        f_iso = filed_dt.isoformat()

        def _flow(
            val: int,
            *,
            _s: str = s_iso,
            _e: str = e_iso,
            _f: str = f_iso,
            _form: str = form,
        ) -> dict[str, Any]:
            return {"start": _s, "end": _e, "filed": _f, "form": _form, "val": val}

        def _inst(
            val: int,
            *,
            _e: str = e_iso,
            _f: str = f_iso,
            _form: str = form,
        ) -> dict[str, Any]:
            return {"end": _e, "filed": _f, "form": _form, "val": val}

        rev_items.append(_flow(base_rev))
        opinc_items.append(_flow(op_inc))
        ni_items.append(_flow(net_inc))
        ocf_items.append(_flow(ocf))
        capex_items.append(_flow(capex))
        sbc_items.append(_flow(sbc_per_q))
        buyback_items.append(_flow(buyback_per_q))
        div_items.append(_flow(10_000_000))
        eq_items.append(_inst(1_500_000_000))
        debt_items.append(_inst(400_000_000))
        cash_items.append(_inst(300_000_000))
        shares_items.append(_inst(shares))

        # Historical price on filed date grows steadily from $60 to $110
        px = Decimal("60") + Decimal(i) * Decimal("2.50")
        prices[filed_dt] = px

    payload = {
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": rev_items}},
                "OperatingIncomeLoss": {"units": {"USD": opinc_items}},
                "NetIncomeLoss": {"units": {"USD": ni_items}},
                "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": ocf_items}},
                "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": capex_items}},
                "ShareBasedCompensation": {"units": {"USD": sbc_items}},
                "PaymentsForRepurchaseOfCommonStock": {"units": {"USD": buyback_items}},
                "PaymentsOfDividendsCommonStock": {"units": {"USD": div_items}},
                "StockholdersEquity": {"units": {"USD": eq_items}},
                "LongTermDebt": {"units": {"USD": debt_items}},
                "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": cash_items}},
                "WeightedAverageNumberOfDilutedSharesOutstanding": {
                    "units": {"shares": shares_items}
                },
            }
        }
    }
    return payload, prices


def test_pit_engine_enforces_strict_as_of_and_computes_three_pillars() -> None:
    payload, prices = _make_synthetic_xbrl_and_prices(num_quarters=20, start_year=2021)
    # 20th quarter ends 2025-12-31, filed 2026-02-04.
    # Set as_of to 2026-01-15 -> 2025-Q4 MUST be excluded (zero look-ahead bias)!
    pack = build_research_pack_from_payloads(
        "ACME",
        payload,
        as_of=date(2026, 1, 15),
        price_history=prices,
        current_price=Decimal("75.00"),
        risk_free_10y_yield_pct=Decimal("4.25"),
        cik="0000001234",
    )

    assert pack.ticker == "ACME"
    assert pack.latest_fiscal_end == date(2025, 9, 30)
    assert pack.latest_filed_date is not None and pack.latest_filed_date <= date(2026, 1, 15)
    assert pack.pit_history_quarters == 16  # 19 quarters -> 16 rolling TTM observations
    assert pack.ttm_pe_valuation.percentile_confidence == "HIGH"
    assert pack.p_fcf_valuation.percentile_confidence == "HIGH"
    assert pack.p_fcf_valuation.buy_zone_price_30pct is not None
    assert pack.p_fcf_valuation.buy_zone_price_30pct > Decimal("0")

    # Pillar 1: ROIC / ROE & cyclical margin peak warning
    assert pack.capital_efficiency.roe_ttm_pct is not None
    assert pack.capital_efficiency.roic_ttm_pct is not None
    assert pack.capital_efficiency.roic_ttm_pct > Decimal("15")
    assert pack.capital_efficiency.cyclical_peak_warning is True

    # Pillar 3: True FCF, True Buyback, and Shrinking Share Count
    sr = pack.shareholder_return
    assert sr.ttm_fcf is not None and sr.ttm_sbc == Decimal("60000000")
    assert sr.ttm_true_fcf == sr.ttm_fcf - Decimal("60000000")
    assert sr.ttm_true_buybacks == Decimal("200000000") - Decimal("60000000")
    assert sr.net_share_change_3y_pct is not None and sr.net_share_change_3y_pct < Decimal("0")
    assert sr.dilution_status == "SHRINKING"
    assert sr.cash_flow_health_tag == "HEALTHY"

    # Markdown formatter works cleanly
    md = format_research_pack_markdown(pack)
    assert "PIT Research Pack — ACME" in md
    assert "True FCF (FCF - SBC)" in md


def test_pit_engine_flags_sbc_heavy_dilution_and_low_window_confidence() -> None:
    payload, prices = _make_synthetic_xbrl_and_prices(
        num_quarters=10,
        start_year=2023,
        shares_start=100_000_000,
        shares_delta_per_q=2_000_000,  # heavy dilution
        sbc_per_q=90_000_000,  # huge SBC
        buyback_per_q=10_000_000,
    )
    pack = build_research_pack_from_payloads(
        "DILUTE",
        payload,
        as_of=date(2026, 12, 1),
        price_history=prices,
        current_price=Decimal("90.00"),
    )
    # 10 quarters -> 7 rolling TTM points (<12) -> LOW confidence, no buy_zone_price
    assert pack.p_fcf_valuation.percentile_confidence == "LOW"
    assert pack.p_fcf_valuation.buy_zone_price_30pct is None
    assert pack.shareholder_return.ttm_true_buybacks == Decimal("-320000000")
    assert pack.shareholder_return.cash_flow_health_tag == "SBC_HEAVY_DILUTION"


def test_sec_filing_slicer_skips_toc_and_respects_budget() -> None:
    toc_prefix = (
        "<html><body><p>TABLE OF CONTENTS</p>"
        "<p>ITEM 1. BUSINESS .... 4</p>"
        "<p>ITEM 1A. RISK FACTORS .... 12</p>"
        "<p>ITEM 7. MANAGEMENT'S DISCUSSION .... 30</p>"
        + ("<p>Filler TOC line.</p>" * 80)
    )
    body = (
        "<h2>ITEM 1. BUSINESS</h2><p>Acme builds durable enterprise cloud widgets.</p>"
        "<h2>ITEM 1A. RISK FACTORS</h2><p>Competition and macro slowdown risks.</p>"
        "<h2>ITEM 7. MANAGEMENT'S DISCUSSION AND ANALYSIS</h2>"
        "<p>Revenue grew 18% YoY. FINANCIAL OUTLOOK: We raise FY2027 EPS guidance to $5.50.</p>"
        "<h2>NOTE 14. SEGMENT INFORMATION</h2>"
        "<p>Cloud segment generated 82% of operating income.</p>"
        "</body></html>"
    )
    res = slice_filing_html(
        toc_prefix + body,
        ticker="ACME",
        form_type="10-K",
        sections=["item1", "item1a", "item7", "segments", "guidance"],
        max_chars_per_section=120,
        as_of=date(2026, 12, 27),
    )
    by_key = {s.section_key: s for s in res.slices}
    assert set(by_key.keys()) == {"item1", "item1a", "item7", "segments", "guidance"}
    assert "durable enterprise cloud widgets" in by_key["item1"].content
    assert "82% of operating income" in by_key["segments"].content
    assert "raise FY2027 EPS guidance" in by_key["guidance"].content
    assert all(s.char_count <= 160 for s in res.slices)


def test_dossier_validator_and_pdi_guidance_red_team_soft_veto(tmp_path: Path) -> None:
    dossiers_dir = tmp_path / "dossiers"
    dossiers_dir.mkdir(parents=True)

    # Invalid dossier: GREEN_BUY_ZONE while guidance_trend=CUT and red_team=CONCERNS_UNRESOLVED
    bad_file = dossiers_dir / "BAD.md"
    bad_file.write_text(
        """---
ticker: "BAD"
asset_track: "SATELLITE_STOCK"
status: "healthy"
last_reviewed: "2026-12-20"
valid_until: "2027-03-20"
percentile_confidence: "HIGH"
buy_zone_price: 100.00
guidance_trend: "CUT"
red_team_status: "CONCERNS_UNRESOLVED"
red_team_concerns:
  - "Management cut FY guidance by 15%."
research_signal: "GREEN_BUY_ZONE"
---
# BAD
""",
        encoding="utf-8",
    )

    store = KnowledgeStore(tmp_path)
    errs = store.validate_all_dossiers()
    assert "BAD.md" in errs
    assert any("guidance_trend=CUT" in e for e in errs["BAD.md"])
    assert any("red_team_status=CONCERNS_UNRESOLVED" in e for e in errs["BAD.md"])

    # Even if someone bypasses validator and passes this dossier into PDI engine,
    # PDI deterministic layer MUST still block GREEN_BUY_ZONE -> YELLOW_ANTI_FOMO.
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snapshot = PortfolioSnapshot(
        as_of=datetime(2026, 12, 27, tzinfo=UTC),
        accounts=[],
        positions=[],
        cash_balances=[],
        invested_value=Decimal("8000"),
        total_cash=Decimal("1000"),
        net_liquidation_value=Decimal("9000"),
        reconciliation=ReconciliationResult(
            passed=True,
            invested_value=Decimal("8000"),
            total_cash=Decimal("1000"),
            net_liquidation_value=Decimal("9000"),
        ),
        aggregated_positions=[
            AggregatedPosition(
                symbol="BAD",
                asset_type=AssetType.EQUITY,
                total_quantity=Decimal("100"),
                weighted_average_cost=Decimal("90.00"),
                market_price=Decimal("80.00"),  # below buy_zone_price=100!
                total_market_value=Decimal("8000"),
                total_unrealized_pnl=Decimal("-1000"),
                weight_pct=Decimal("8.00"),
            )
        ],
        dq_report=DataQualityReport(
            checked_at=datetime(2026, 12, 27, tzinfo=UTC),
            status=DataQualityStatus.PASSED,
            passed=True,
        ),
    )
    loaded = store.load_dossiers()
    assert isinstance(loaded["BAD"], DossierSummary)
    assert loaded["BAD"].guidance_trend == "CUT"
    assert loaded["BAD"].red_team_status == "CONCERNS_UNRESOLVED"

    pdi = evaluate_portfolio_decisions(snapshot, constitution, dossiers=loaded)
    rec = pdi.recommendations[0]
    assert rec.satellite_gate == SatelliteGateStatus.YELLOW_ANTI_FOMO
    assert "guidance_trend=CUT" in rec.conflict_resolution_note
    assert "CONCERNS_UNRESOLVED" in rec.conflict_resolution_note


def test_cli_validate_dossiers_on_repo_knowledge() -> None:
    rc = cli_main(["validate-dossiers", "--knowledge-dir", "knowledge"])
    assert rc == 0
