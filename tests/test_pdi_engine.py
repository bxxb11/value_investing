"""Tests for PRD v1.6 P0-P2, 4-state satellite gate, SEC Form 12b-25, and independent P1 alerts."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import httpx

from investment_agent.config.constitution import load_constitution
from investment_agent.data_sources.sec_edgar import (
    FundamentalSummary,
    SecEdgarClient,
    parse_recent_submissions_12b25,
)
from investment_agent.knowledge.models import DossierSummary
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import (
    FundamentalsStatus,
    PDIAction,
    ResolutionPriority,
    SatelliteGateStatus,
)
from investment_agent.portfolio.snapshot import build_portfolio_snapshot


def _make_snapshot(
    *,
    symbol: str = "NVDA",
    asset_type: AssetType = AssetType.EQUITY,
    price: Decimal = Decimal("100"),
    qty: Decimal = Decimal("100"),
    cash: Decimal = Decimal("90000"),
    price_date: date = date(2026, 11, 27),
):
    as_of_date = date(2026, 11, 27)
    acct = Account(
        account_id="robinhood_taxable",
        broker="robinhood",
        account_name="Robinhood Taxable",
        account_type=AccountType.TAXABLE,
    )
    pos = Position(
        account_id="robinhood_taxable",
        broker="robinhood",
        symbol=symbol,
        asset_type=asset_type,
        quantity=qty,
        average_cost=price,
        cost_basis=qty * price,
        market_price=price,
        market_value=qty * price,
        as_of=datetime(2026, 11, 27, 16, 0, tzinfo=UTC),
        source="test",
    )
    cash_bal = CashBalance(
        account_id="robinhood_taxable",
        broker="robinhood",
        amount=cash,
        as_of=datetime(2026, 11, 27, 16, 0, tzinfo=UTC),
        source="test",
    )
    mp = MarketPrice(
        symbol=symbol,
        price_date=price_date,
        close_price=price,
        currency="USD",
        source="test",
    )
    return build_portfolio_snapshot(
        accounts=[acct],
        positions=[pos],
        cash_balances=[cash_bal],
        market_prices=[mp],
        reference_date=as_of_date,
        as_of=datetime(2026, 11, 27, 16, 0, tzinfo=UTC),
    )


def test_p0_blocks_recommendations_on_stale_price() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _make_snapshot(price_date=date(2026, 11, 10))
    res = evaluate_portfolio_decisions(snap, constitution)
    assert res.blocked_by_dq is True
    assert res.recommendations == []


def test_satellite_missing_or_stale_dossier_outputs_gray_data_missing() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _make_snapshot(symbol="NVDA", price=Decimal("120"))

    # Missing dossier -> GRAY_DATA_MISSING (ends default HEALTHY)
    res_missing = evaluate_portfolio_decisions(snap, constitution, dossiers={})
    rec = res_missing.recommendations[0]
    assert rec.action is None
    assert rec.satellite_gate == SatelliteGateStatus.GRAY_DATA_MISSING
    assert rec.fundamentals_status == FundamentalsStatus.UNKNOWN
    assert rec.assumptions_stale is True

    # Stale dossier (>120d old) -> GRAY_DATA_MISSING
    res_stale = evaluate_portfolio_decisions(
        snap,
        constitution,
        dossiers={
            "NVDA": DossierSummary(
                symbol="NVDA",
                status="healthy",
                buy_zone_price=Decimal("140"),
                last_reviewed=date(2026, 1, 1),
            )
        },
    )
    assert res_stale.recommendations[0].satellite_gate == SatelliteGateStatus.GRAY_DATA_MISSING


def test_satellite_4_state_yellow_vs_green_buy_zone() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    dossier = DossierSummary(
        symbol="MCD",
        status="healthy",
        profit_engine="Franchised restaurant royalties & rent (>= 80% operating income)",
        primary_gate_metric="P/FCF",
        percentile_confidence="HIGH",
        buy_zone_price=Decimal("260"),
        last_reviewed=date(2026, 11, 20),
        valid_until=date(2027, 2, 20),
    )

    # Current price 280 >= buy_zone_price 260 -> YELLOW_ANTI_FOMO
    snap_high = _make_snapshot(symbol="MCD", price=Decimal("280"), qty=Decimal("20"))
    res_high = evaluate_portfolio_decisions(snap_high, constitution, dossiers={"MCD": dossier})
    rec_high = res_high.recommendations[0]
    assert rec_high.action is None
    assert rec_high.satellite_gate == SatelliteGateStatus.YELLOW_ANTI_FOMO

    # Current price 250 < buy_zone_price 260 + HIGH confidence -> GREEN_BUY_ZONE
    snap_low = _make_snapshot(symbol="MCD", price=Decimal("250"), qty=Decimal("20"))
    res_low = evaluate_portfolio_decisions(snap_low, constitution, dossiers={"MCD": dossier})
    rec_low = res_low.recommendations[0]
    assert rec_low.action is None
    assert rec_low.satellite_gate == SatelliteGateStatus.GREEN_BUY_ZONE
    assert rec_low.buy_zone_price == Decimal("260")

    # percentile_confidence=LOW (< 12 quarters) -> forbids auto-green, suppresses to YELLOW
    dossier_low = dossier.model_copy(update={"percentile_confidence": "LOW"})
    res_low_conf = evaluate_portfolio_decisions(
        snap_low, constitution, dossiers={"MCD": dossier_low}
    )
    assert res_low_conf.recommendations[0].satellite_gate == SatelliteGateStatus.YELLOW_ANTI_FOMO

    # percentile_confidence=MISSING -> GRAY_DATA_MISSING
    dossier_missing = dossier.model_copy(update={"percentile_confidence": "MISSING"})
    res_miss_conf = evaluate_portfolio_decisions(
        snap_low, constitution, dossiers={"MCD": dossier_missing}
    )
    assert res_miss_conf.recommendations[0].satellite_gate == SatelliteGateStatus.GRAY_DATA_MISSING

    # Cognitive YELLOW_ANTI_FOMO (e.g. cyclical peak / sanity fail) blocks auto-green
    dossier_cog_yellow = dossier.model_copy(update={"research_signal": "YELLOW_ANTI_FOMO"})
    res_cog = evaluate_portfolio_decisions(
        snap_low, constitution, dossiers={"MCD": dossier_cog_yellow}
    )
    assert res_cog.recommendations[0].satellite_gate == SatelliteGateStatus.YELLOW_ANTI_FOMO

    # Expired valid_until -> GRAY_DATA_MISSING
    dossier_expired = dossier.model_copy(update={"valid_until": date(2026, 11, 1)})
    res_exp = evaluate_portfolio_decisions(
        snap_low, constitution, dossiers={"MCD": dossier_expired}
    )
    assert res_exp.recommendations[0].satellite_gate == SatelliteGateStatus.GRAY_DATA_MISSING


def test_circuit_breaker_beats_gray_and_enforces_symmetric_unfreeze() -> None:
    from investment_agent.knowledge.models import UnfreezeCondition

    constitution = load_constitution("config/investment_constitution.yaml")
    # 50% weight -> breaches 15% single-stock P1 cap
    snap = _make_snapshot(
        symbol="SMCI", price=Decimal("50"), qty=Decimal("1000"), cash=Decimal("50000")
    )

    # Case 1: SEC Form 12b-25 even when dossier is completely MISSING -> CIRCUIT_BREAKER_HOLD wins
    edgar_12b25 = FundamentalSummary(
        symbol="SMCI",
        filed_date=date(2026, 11, 1),
        form_12b25_alerts=[
            "SEC Form 12b-25 延迟财报披露（NT 10-K，申报日 2026-11-15，距今 12 天）"
        ],
        has_12b25_late_filing=True,
    )
    res_12b25 = evaluate_portfolio_decisions(
        snap,
        constitution,
        dossiers={},
        fundamentals_by_symbol={"SMCI": edgar_12b25},
    )
    rec = res_12b25.recommendations[0]
    assert rec.action is None
    assert rec.satellite_gate == SatelliteGateStatus.CIRCUIT_BREAKER_HOLD
    assert rec.resolution_priority == ResolutionPriority.P2
    # P1 >15% is emitted as independent alert banner without overwriting CIRCUIT_BREAKER_HOLD
    assert any(a.alert_type == "SINGLE_STOCK_CAP" for a in res_12b25.p1_alerts)
    assert len(rec.p1_alerts) == 1

    # Case 2: Pending unfreeze_conditions keeps CIRCUIT_BREAKER_HOLD active even if flags cleared
    dossier_pending_uf = DossierSummary(
        symbol="SMCI",
        status="watch",
        percentile_confidence="HIGH",
        buy_zone_price=Decimal("80"),
        circuit_breaker_flags=[],
        unfreeze_conditions=[
            UnfreezeCondition(
                condition="提交经审计的 10-K 并获无保留审计意见",
                status="pending",
                verification_source="SEC EDGAR",
            )
        ],
        last_reviewed=date(2026, 11, 20),
    )
    res_uf = evaluate_portfolio_decisions(
        snap, constitution, dossiers={"SMCI": dossier_pending_uf}
    )
    assert res_uf.recommendations[0].satellite_gate == SatelliteGateStatus.CIRCUIT_BREAKER_HOLD
    assert len(res_uf.recommendations[0].unfreeze_conditions) == 1

    # Case 3: Once all unfreeze_conditions are cleared, gate unfreezes cleanly
    dossier_cleared = dossier_pending_uf.model_copy(
        update={
            "status": "healthy",
            "unfreeze_conditions": [
                UnfreezeCondition(
                    condition="提交经审计的 10-K 并获无保留审计意见",
                    status="cleared",
                    verification_source="SEC EDGAR",
                )
            ],
        }
    )
    res_ok = evaluate_portfolio_decisions(snap, constitution, dossiers={"SMCI": dossier_cleared})
    assert res_ok.recommendations[0].satellite_gate == SatelliteGateStatus.GREEN_BUY_ZONE


def test_core_etf_never_trims_and_prohibited_etf_flags_p1() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap_voo = _make_snapshot(symbol="VOO", asset_type=AssetType.ETF, price=Decimal("600"))
    res_voo = evaluate_portfolio_decisions(snap_voo, constitution)
    assert res_voo.recommendations[0].action == PDIAction.HOLD
    assert res_voo.recommendations[0].satellite_gate is None

    snap_tqqq = _make_snapshot(symbol="TQQQ", asset_type=AssetType.ETF, price=Decimal("80"))
    res_tqqq = evaluate_portfolio_decisions(snap_tqqq, constitution)
    assert res_tqqq.recommendations[0].action == PDIAction.EXIT_REVIEW
    assert any(a.alert_type == "PROHIBITED_ASSET" for a in res_tqqq.p1_alerts)

    # Configured core ETFs (e.g. QQQM) must still route to ETF branch even if snapshot says EQUITY
    snap_qqqm = _make_snapshot(symbol="QQQM", asset_type=AssetType.EQUITY, price=Decimal("500"))
    res_qqqm = evaluate_portfolio_decisions(snap_qqqm, constitution)
    assert res_qqqm.recommendations[0].action == PDIAction.HOLD
    assert res_qqqm.recommendations[0].satellite_gate is None


def test_parse_recent_submissions_12b25_and_client_fetch() -> None:
    submissions = {
        "filings": {
            "recent": {
                "form": ["10-Q", "NT 10-K", "8-K", "NT 10-Q"],
                "filingDate": ["2026-11-01", "2026-10-15", "2026-09-01", "2024-01-01"],
            }
        }
    }
    alerts = parse_recent_submissions_12b25(
        submissions, reference_date=date(2026, 11, 27), lookback_days=365
    )
    assert len(alerts) == 1
    assert "NT 10-K" in alerts[0]

    def _handler(request: httpx.Request) -> httpx.Response:
        if "companyfacts" in str(request.url):
            return httpx.Response(200, json={"facts": {"us-gaap": {}, "dei": {}}})
        if "submissions" in str(request.url):
            return httpx.Response(200, json=submissions)
        return httpx.Response(404)

    client = SecEdgarClient(client=httpx.Client(transport=httpx.MockTransport(_handler)))
    summary = client.fetch_fundamental_summary(
        "SMCI", cik="0001375365", reference_date=date(2026, 11, 27)
    )
    assert summary.has_12b25_late_filing is True
    assert len(summary.form_12b25_alerts) == 1


def test_prd_v1_8_six_state_priority_and_override_guard() -> None:
    import pytest

    from investment_agent.knowledge.models import (
        IndustryTrackSummary,
        OverrideScope,
        RejectionCategory,
        ScopedOverride,
    )
    from investment_agent.knowledge.overrides import evaluate_override_for_recommendation

    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _make_snapshot(
        symbol="MCD", price=Decimal("280"), qty=Decimal("20"), cash=Decimal("94400")
    )

    # Kill criteria beats stale GRAY_DATA_MISSING
    d_kc_stale = DossierSummary(
        symbol="MCD",
        status="healthy",
        percentile_confidence="MISSING",
        kill_criteria_triggered=True,
        kill_criteria_reasons=["Core franchise royalty rate structurally cut"],
        last_reviewed=date(2025, 1, 1),
    )
    res_kc = evaluate_portfolio_decisions(snap, constitution, dossiers={"MCD": d_kc_stale})
    rec_kc = res_kc.recommendations[0]
    assert rec_kc.satellite_gate == SatelliteGateStatus.EXIT_KILL_CRITERIA
    assert "Kill Criteria" in rec_kc.conflict_resolution_note

    # CIRCUIT_BREAKER_HOLD beats EXIT_KILL_CRITERIA
    d_cb_and_kc = d_kc_stale.model_copy(update={"circuit_breaker_flags": ["SEC 12b-25 filing"]})
    res_cb = evaluate_portfolio_decisions(snap, constitution, dossiers={"MCD": d_cb_and_kc})
    assert res_cb.recommendations[0].satellite_gate == SatelliteGateStatus.CIRCUIT_BREAKER_HOLD

    # ScopedOverride schema forbids EXIT_KILL_CRITERIA
    with pytest.raises(ValueError, match="EXIT_KILL_CRITERIA"):
        ScopedOverride(
            id="ov-bad",
            symbol="MCD",
            scope=OverrideScope.PDI_ACTION,
            suppressed_actions=["EXIT_KILL_CRITERIA"],
            rejection_category=RejectionCategory.TAX_TIMING,
            reason="Do not want to realize gain",
            created_at=date(2026, 11, 27),
            expires_at=date(2026, 12, 10),
        )

    # Runtime evaluator also refuses to suppress EXIT_KILL_CRITERIA
    ov_generic = ScopedOverride(
        id="ov-gen",
        symbol="MCD",
        scope=OverrideScope.PDI_ACTION,
        suppressed_actions=["GREEN_BUY_ZONE"],
        rejection_category=RejectionCategory.VALUATION_MODEL_MISMATCH,
        reason="Prefer lower price",
        created_at=date(2026, 11, 27),
        expires_at=date(2026, 12, 10),
    )
    ev = evaluate_override_for_recommendation(
        ov_generic, rec_kc, as_of_date=date(2026, 11, 27), max_ttl_days=14
    )
    assert ev.is_suppressed is False
    assert "EXIT_KILL_CRITERIA" in ev.invalidation_reason
    assert "kill-criteria" in ev.note

    # Pure-advisory industry context: STRUCTURAL_HEADWIND never downgrades GREEN_BUY_ZONE
    d_green = DossierSummary(
        symbol="MCD",
        status="healthy",
        percentile_confidence="HIGH",
        buy_zone_price=Decimal("260"),
        starter_buy_price=Decimal("290"),
        fair_value_mid_price=Decimal("310"),
        trim_zone_price=Decimal("380"),
        estimated_5y_irr_pct=Decimal("12.5"),
        industry_slug="fast-food",
        last_reviewed=date(2026, 11, 20),
        valid_until=date(2027, 2, 20),
    )
    headwind_ind = IndustryTrackSummary(
        slug="fast-food",
        name="Fast Food",
        trend_regime="STRUCTURAL_HEADWIND",
        one_line_trend="Traffic slowing across QSR peers",
    )
    snap_deep = _make_snapshot(
        symbol="MCD", price=Decimal("250"), qty=Decimal("10"), cash=Decimal("97500")
    )
    res_ind = evaluate_portfolio_decisions(
        snap_deep,
        constitution,
        dossiers={"MCD": d_green},
        industries_by_slug={"fast-food": headwind_ind},
    )
    rec_ind = res_ind.recommendations[0]
    assert rec_ind.satellite_gate == SatelliteGateStatus.GREEN_BUY_ZONE
    assert rec_ind.industry_trend_regime == "STRUCTURAL_HEADWIND"
    assert rec_ind.industry_context_note == "Traffic slowing across QSR peers"


def test_prd_v1_8_dual_buy_zone_winner_buffer_and_watchlist() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    d_mcd = DossierSummary(
        symbol="MCD",
        status="healthy",
        percentile_confidence="HIGH",
        buy_zone_price=Decimal("260"),
        starter_buy_price=Decimal("290"),
        fair_value_mid_price=Decimal("310"),
        trim_zone_price=Decimal("380"),
        estimated_5y_irr_pct=Decimal("11.0"),
        initial_target_weight_pct=Decimal("6.0"),
        last_reviewed=date(2026, 11, 20),
        valid_until=date(2027, 2, 20),
    )

    # Starter zone with IRR >= 10% -> GREEN_STARTER + 1/3 tranche budget ($100k * 6% / 3 = $2000)
    snap_starter = _make_snapshot(
        symbol="MCD", price=Decimal("275"), qty=Decimal("2"), cash=Decimal("99450")
    )
    res_st = evaluate_portfolio_decisions(snap_starter, constitution, dossiers={"MCD": d_mcd})
    rec_st = res_st.recommendations[0]
    assert rec_st.satellite_gate == SatelliteGateStatus.GREEN_STARTER
    assert rec_st.is_buy_signal is True
    assert rec_st.tranche_budget_usd == Decimal("1450.00")
    assert "1/3" in rec_st.sizing_hint

    # Starter zone with IRR < 10% -> suppressed to YELLOW_ANTI_FOMO
    d_low_irr = d_mcd.model_copy(update={"estimated_5y_irr_pct": Decimal("8.0")})
    res_low_irr = evaluate_portfolio_decisions(
        snap_starter, constitution, dossiers={"MCD": d_low_irr}
    )
    assert res_low_irr.recommendations[0].satellite_gate == SatelliteGateStatus.YELLOW_ANTI_FOMO

    # Bubble trim line ($390 >= $380) with low IRR (< 6.25%) -> PROFIT_TAKE_TRIM
    d_trim = d_mcd.model_copy(update={"estimated_5y_irr_pct": Decimal("5.0")})
    snap_trim = _make_snapshot(
        symbol="MCD", price=Decimal("390"), qty=Decimal("10"), cash=Decimal("96100")
    )
    res_trim = evaluate_portfolio_decisions(snap_trim, constitution, dossiers={"MCD": d_trim})
    assert res_trim.recommendations[0].satellite_gate == SatelliteGateStatus.PROFIT_TAKE_TRIM

    # 15%..25% winner drift buffer -> SINGLE_STOCK_CAP mentions 赢家宽容带, not PROFIT_TAKE_TRIM
    snap_buf = _make_snapshot(
        symbol="MCD", price=Decimal("275"), qty=Decimal("80"), cash=Decimal("78000")
    )  # 22% weight
    res_buf = evaluate_portfolio_decisions(snap_buf, constitution, dossiers={"MCD": d_mcd})
    rec_buf = res_buf.recommendations[0]
    assert rec_buf.satellite_gate == SatelliteGateStatus.GREEN_STARTER
    assert any("赢家宽容带" in a.message for a in res_buf.p1_alerts)

    # >25% winner soft cap at/above fair value mid -> PROFIT_TAKE_TRIM
    snap_over = _make_snapshot(
        symbol="MCD", price=Decimal("320"), qty=Decimal("100"), cash=Decimal("68000")
    )  # 32% weight >= $310 fair_mid
    res_over = evaluate_portfolio_decisions(snap_over, constitution, dossiers={"MCD": d_mcd})
    assert res_over.recommendations[0].satellite_gate == SatelliteGateStatus.PROFIT_TAKE_TRIM

    # Unheld watchlist vigil: GREEN_STARTER at $275, and overvalued stays YELLOW_ANTI_FOMO
    snap_other = _make_snapshot(
        symbol="VOO", asset_type=AssetType.ETF, price=Decimal("500"), qty=Decimal("100")
    )
    res_wl_buy = evaluate_portfolio_decisions(
        snap_other,
        constitution,
        dossiers={"MCD": d_mcd},
        watchlist_prices={"MCD": Decimal("275")},
    )
    wl_buy = next(r for r in res_wl_buy.recommendations if r.symbol == "MCD")
    assert wl_buy.is_watchlist is True
    assert wl_buy.satellite_gate == SatelliteGateStatus.GREEN_STARTER

    res_wl_hi = evaluate_portfolio_decisions(
        snap_other,
        constitution,
        dossiers={"MCD": d_trim},
        watchlist_prices={"MCD": Decimal("400")},
    )
    wl_hi = next(r for r in res_wl_hi.recommendations if r.symbol == "MCD")
    assert wl_hi.is_watchlist is True
    assert wl_hi.satellite_gate == SatelliteGateStatus.YELLOW_ANTI_FOMO

