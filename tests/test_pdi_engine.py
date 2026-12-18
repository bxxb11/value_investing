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
