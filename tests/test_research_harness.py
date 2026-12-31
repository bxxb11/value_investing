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


def test_research_pack_four_bands_and_5y_irr() -> None:
    facts, prices = _make_synthetic_xbrl_and_prices(num_quarters=20)
    latest_dt = max(prices.keys())
    pack = build_research_pack_from_payloads(
        "TEST",
        facts,
        as_of=latest_dt,
        price_history=prices,
        window_start="2021-Q4",
        current_price=Decimal("80.00"),
    )
    pfcf = pack.p_fcf_valuation
    assert pfcf.percentile_confidence == "HIGH"
    assert pfcf.deep_buy_low_price is not None
    assert pfcf.buy_zone_price_30pct is not None
    assert pfcf.starter_buy_high_price is not None
    assert pfcf.fair_value_high_price is not None
    assert pfcf.trim_zone_low_price is not None
    assert pfcf.trim_zone_high_price is not None
    assert (
        pfcf.deep_buy_low_price
        <= pfcf.buy_zone_price_30pct
        <= pfcf.starter_buy_high_price
        <= pfcf.fair_value_high_price
        <= pfcf.trim_zone_low_price
        <= pfcf.trim_zone_high_price
    )
    assert pack.absolute_sanity.estimated_5y_irr_pct is not None
    md = format_research_pack_markdown(pack)
    assert "四档动态窗口价格带" in md
    assert "5Y 隐含年化回报 (IRR)" in md


def test_industry_pulse_regimes_offline() -> None:
    from investment_agent.research.industry_pulse import (
        build_industry_pulse,
        format_industry_pulse_markdown,
    )

    def _closes(start: float, end: float, n: int = 260) -> list[float]:
        step = (end - start) / max(1, n - 1)
        return [start + step * i for i in range(n)]

    # 1. STRUCTURAL_TAILWIND
    def _tailwind_fetcher(*_args, **_kwargs):
        return {
            "etf_symbol": "SMH",
            "benchmark_symbol": "VOO",
            "etf_closes": _closes(100.0, 140.0),
            "benchmark_closes": _closes(100.0, 115.0),
            "etf_info": {"forwardPE": 25.0},
            "peers": [
                {
                    "ticker": "NVDA",
                    "info": {
                        "marketCap": 3e12,
                        "revenueGrowth": 0.45,
                        "grossMargins": 0.72,
                        "operatingMargins": 0.60,
                        "returnOnEquity": 0.90,
                        "forwardPE": 28.0,
                    },
                    "eps_revision_trend": "UP",
                }
            ],
        }

    rep_tw = build_industry_pulse("SMH", ["NVDA"], data_fetcher=_tailwind_fetcher)
    assert rep_tw.suggested_trend_regime == "STRUCTURAL_TAILWIND"
    assert rep_tw.consensus_pulse == "BROAD_UPGRADE"
    md = format_industry_pulse_markdown(rep_tw)
    assert "STRUCTURAL_TAILWIND" in md
    assert "纯参考" in md

    # 2. PEAK_OVERHEATED
    def _peak_fetcher(*_args, **_kwargs):
        data = _tailwind_fetcher()
        data["etf_closes"] = _closes(100.0, 180.0)
        data["peers"][0]["info"]["forwardPE"] = 45.0
        return data

    rep_pk = build_industry_pulse("SMH", ["NVDA"], data_fetcher=_peak_fetcher)
    assert rep_pk.suggested_trend_regime == "PEAK_OVERHEATED"

    # 3. STRUCTURAL_HEADWIND
    def _headwind_fetcher(*_args, **_kwargs):
        data = _tailwind_fetcher()
        data["etf_closes"] = _closes(100.0, 85.0)
        data["peers"][0]["info"]["revenueGrowth"] = -0.08
        data["peers"][0]["eps_revision_trend"] = "DOWN"
        return data

    rep_hw = build_industry_pulse("XRT", ["KSS"], data_fetcher=_headwind_fetcher)
    assert rep_hw.suggested_trend_regime == "STRUCTURAL_HEADWIND"
    assert rep_hw.consensus_pulse == "BROAD_DOWNGRADE"

    # 4. CYCLICAL_BOTTOMING (drawdown >= 15% with UP revisions)
    def _bottom_fetcher(*_args, **_kwargs):
        closes = [100.0] * 100 + [120.0] * 50 + [95.0] * 110
        data = _tailwind_fetcher()
        data["etf_closes"] = closes
        data["peers"][0]["info"]["revenueGrowth"] = 0.03
        data["peers"][0]["info"]["forwardPE"] = 18.0
        data["peers"][0]["eps_revision_trend"] = "UP"
        return data

    rep_bt = build_industry_pulse("SOXX", ["TXN"], data_fetcher=_bottom_fetcher)
    assert rep_bt.suggested_trend_regime == "CYCLICAL_BOTTOMING"


def test_validate_dossiers_warnings_price_bands_and_industries(
    tmp_path: Path, capsys
) -> None:
    import json

    dossiers_dir = tmp_path / "dossiers"
    industries_dir = tmp_path / "industries"
    dossiers_dir.mkdir(parents=True)
    industries_dir.mkdir(parents=True)

    # Valid dossier missing industry_slug -> warning only (exit code 0)
    (dossiers_dir / "MCD.md").write_text(
        """---
ticker: "MCD"
asset_track: "SATELLITE_STOCK"
status: "healthy"
last_reviewed: "2026-12-20"
valid_until: "2027-03-20"
percentile_confidence: "HIGH"
deep_buy_low_price: 230.0
buy_zone_price: 260.0
starter_buy_price: 290.0
fair_value_mid_price: 310.0
fair_value_high_price: 330.0
trim_zone_price: 380.0
research_signal: "GREEN_STARTER"
---
# MCD
""",
        encoding="utf-8",
    )
    rc_ok = cli_main(["validate-dossiers", "--knowledge-dir", str(tmp_path)])
    assert rc_ok == 0
    out_ok = json.loads(capsys.readouterr().out)
    assert out_ok["status"] == "VALID"
    assert out_ok["errors"] == {}
    assert "MCD.md" in out_ok["warnings"]

    # Non-monotonic price bands -> blocking error
    (dossiers_dir / "BADBAND.md").write_text(
        """---
ticker: "BADBAND"
asset_track: "SATELLITE_STOCK"
status: "healthy"
last_reviewed: "2026-12-20"
valid_until: "2027-03-20"
percentile_confidence: "HIGH"
buy_zone_price: 300.0
starter_buy_price: 250.0
research_signal: "YELLOW_ANTI_FOMO"
---
# BADBAND
""",
        encoding="utf-8",
    )
    store = KnowledgeStore(tmp_path)
    errs, warns = store.validate_all_dossiers_with_warnings()
    assert "BADBAND.md" in errs
    assert any("顺序非法" in e for e in errs["BADBAND.md"])
    assert "MCD.md" in warns

    # Invalid industry file -> validate-dossiers exits 1
    (dossiers_dir / "BADBAND.md").unlink()
    (industries_dir / "bad-ind.md").write_text(
        """---
slug: "bad-ind"
name: "Bad Industry"
status: "active"
trend_regime: "TO_THE_MOON"
---
""",
        encoding="utf-8",
    )
    rc_ind_err = cli_main(["validate-dossiers", "--knowledge-dir", str(tmp_path)])
    assert rc_ind_err == 1
    out_err = json.loads(capsys.readouterr().out)
    assert out_err["status"] == "INVALID"
    assert "bad-ind.md" in out_err["industry_errors"]


def test_pit_engine_ignores_later_comparative_refilings() -> None:
    facts, prices = _make_synthetic_xbrl_and_prices(num_quarters=20, start_year=2021)
    # Pick an older quarter (e.g. index 8: 2023-03-31, originally filed 2023-05-05)
    target_end = "2023-03-31"
    target_start = (date(2023, 3, 31) - timedelta(days=89)).isoformat()
    orig_filed = date(2023, 5, 5)
    refi_filed = date(2025, 5, 5)
    # Make price on comparative refiling date drastically higher (3x)
    prices[orig_filed] = Decimal("80.00")
    prices[refi_filed] = Decimal("240.00")

    us_gaap = facts["facts"]["us-gaap"]
    for concept in ("Revenues", "NetIncomeLoss"):
        us_gaap[concept]["units"]["USD"].append(
            {
                "start": target_start,
                "end": target_end,
                "filed": refi_filed.isoformat(),
                "form": "10-Q",
                "val": us_gaap[concept]["units"]["USD"][8]["val"],
            }
        )

    latest_dt = max(prices.keys())
    pack = build_research_pack_from_payloads(
        "PITTEST",
        facts,
        as_of=latest_dt,
        price_history=prices,
        window_start="2021-Q4",
        current_price=Decimal("100.00"),
    )
    # Ensure the 2023-Q1 filing stayed on the earliest filed date (not 2025-05-05)
    assert pack.p_fcf_valuation.percentile_confidence == "HIGH"
    # Confirm against a clean baseline without the comparative refiling
    clean_facts, clean_prices = _make_synthetic_xbrl_and_prices(num_quarters=20, start_year=2021)
    clean_prices[orig_filed] = Decimal("80.00")
    clean_prices[refi_filed] = Decimal("240.00")
    clean_pack = build_research_pack_from_payloads(
        "PITTEST",
        clean_facts,
        as_of=latest_dt,
        price_history=clean_prices,
        window_start="2021-Q4",
        current_price=Decimal("100.00"),
    )
    assert pack.ttm_pe_valuation.median_value == clean_pack.ttm_pe_valuation.median_value
    assert pack.p_fcf_valuation.median_value == clean_pack.p_fcf_valuation.median_value


def test_pit_engine_negative_equity_clears_latest_roe() -> None:
    facts, prices = _make_synthetic_xbrl_and_prices(num_quarters=16, start_year=2022)
    eq_items = facts["facts"]["us-gaap"]["StockholdersEquity"]["units"]["USD"]
    # Turn equity negative for the final 4 quarters while keeping debt large so IC > 0
    for item in eq_items[-4:]:
        item["val"] = -200_000_000
    debt_items = facts["facts"]["us-gaap"]["LongTermDebt"]["units"]["USD"]
    for item in debt_items[-4:]:
        item["val"] = 2_500_000_000

    latest_dt = max(prices.keys())
    pack = build_research_pack_from_payloads(
        "BUYBK",
        facts,
        as_of=latest_dt,
        price_history=prices,
        current_price=Decimal("90.00"),
    )
    assert pack.capital_efficiency.roe_ttm_pct is None
    assert "净资产为负" in pack.capital_efficiency.capital_efficiency_note
    assert pack.capital_efficiency.roic_ttm_pct is not None


def test_5y_irr_avoids_buyback_double_counting_with_eps_growth() -> None:
    from investment_agent.research.models import GuidanceAndEstimateMetrics

    # High buyback ($50M/q = $200M/yr) vs small dividend ($10M/q = $40M/yr)
    facts, prices = _make_synthetic_xbrl_and_prices(
        num_quarters=20,
        start_year=2021,
        sbc_per_q=10_000_000,
        buyback_per_q=50_000_000,
    )
    latest_dt = max(prices.keys())
    g_with_eps = GuidanceAndEstimateMetrics(implied_eps_growth_pct=Decimal("7.50"))
    pack_eps = build_research_pack_from_payloads(
        "DIVBB",
        facts,
        as_of=latest_dt,
        price_history=prices,
        guidance_metrics=g_with_eps,
        window_start="2021-Q4",
        current_price=Decimal("80.00"),
    )
    # Without EPS growth -> uses net_shareholder_yield_pct (dividend + true buyback)
    pack_no_eps = build_research_pack_from_payloads(
        "DIVBB",
        facts,
        as_of=latest_dt,
        price_history=prices,
        guidance_metrics=GuidanceAndEstimateMetrics(),
        window_start="2021-Q4",
        current_price=Decimal("80.00"),
    )
    assert pack_eps.absolute_sanity.estimated_5y_irr_pct is not None
    assert pack_no_eps.absolute_sanity.estimated_5y_irr_pct is not None
    assert "股息率" in pack_eps.absolute_sanity.irr_assumptions
    assert "已含回购缩股" in pack_eps.absolute_sanity.irr_assumptions
    assert "净股东回报率" in pack_no_eps.absolute_sanity.irr_assumptions

    # Verify exact difference matches implied growth delta minus omitted buyback yield
    mkt_cap = pack_eps.market_cap
    assert mkt_cap is not None and mkt_cap > Decimal("0")
    div_y = (pack_eps.shareholder_return.ttm_dividends_paid / mkt_cap) * Decimal("100")
    net_sh_y = pack_eps.shareholder_return.net_shareholder_yield_pct
    assert net_sh_y is not None and net_sh_y > div_y + Decimal("1.0")
    # Comparing at fixed 5.0% growth vs 7.5% growth isolates buyback removal cleanly
    g_5 = GuidanceAndEstimateMetrics(implied_eps_growth_pct=Decimal("5.00"))
    pack_eps_5 = build_research_pack_from_payloads(
        "DIVBB",
        facts,
        as_of=latest_dt,
        price_history=prices,
        guidance_metrics=g_5,
        window_start="2021-Q4",
        current_price=Decimal("80.00"),
    )
    assert pack_eps_5.absolute_sanity.estimated_5y_irr_pct is not None
    assert (
        pack_no_eps.absolute_sanity.estimated_5y_irr_pct
        > pack_eps_5.absolute_sanity.estimated_5y_irr_pct
    )



