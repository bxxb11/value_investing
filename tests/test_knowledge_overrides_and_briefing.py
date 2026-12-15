"""Tests for engine_calibration externalization and lean knowledge/override lifecycle."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.cli import main as cli_main
from investment_agent.config.constitution import load_constitution
from investment_agent.data_sources.diagnostics_provider import (
    RawDiagnosticsInput,
    StaticDiagnosticsDataProvider,
)
from investment_agent.diagnostics import run_diagnostics
from investment_agent.knowledge import (
    InvalidationTriggers,
    KnowledgeStore,
    OverrideStatus,
    RecommendationLedgerEntry,
    ScopedOverride,
    build_knowledge_context,
)
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import (
    FundamentalsStatus,
    PDIAction,
    ThesisRecord,
    ValuationAnchor,
)
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
from investment_agent.strategy import route_monthly_dca


def _build_voo_nvda_snapshot(
    *,
    as_of_date: date = date(2026, 12, 1),
    nvda_qty: Decimal = Decimal("180"),
    nvda_price: Decimal = Decimal("100"),
    voo_qty: Decimal = Decimal("140"),
    voo_price: Decimal = Decimal("500"),
    cash_amt: Decimal = Decimal("12000"),
):
    as_of = datetime(as_of_date.year, as_of_date.month, as_of_date.day, 16, 0, tzinfo=UTC)
    acct = Account(
        account_id="robinhood_RH-1",
        broker=Broker.ROBINHOOD,
        account_type=AccountType.TAXABLE,
    )
    pos = [
        Position(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            symbol="VOO",
            asset_type=AssetType.ETF,
            quantity=voo_qty,
            average_cost=Decimal("450"),
            market_price=voo_price,
            market_value=voo_qty * voo_price,
            as_of=as_of,
            source="test",
        ),
        Position(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            symbol="NVDA",
            asset_type=AssetType.EQUITY,
            quantity=nvda_qty,
            average_cost=Decimal("80"),
            market_price=nvda_price,
            market_value=nvda_qty * nvda_price,
            as_of=as_of,
            source="test",
        ),
    ]
    cash = [
        CashBalance(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            amount=cash_amt,
            as_of=as_of,
            source="test",
        )
    ]
    prices = [
        MarketPrice(symbol="VOO", price_date=as_of_date, close_price=voo_price),
        MarketPrice(symbol="NVDA", price_date=as_of_date, close_price=nvda_price),
    ]
    return build_portfolio_snapshot(
        accounts=[acct],
        positions=pos,
        cash_balances=cash,
        market_prices=prices,
        as_of=as_of,
        reference_date=as_of_date,
    )


def test_engine_calibration_externalizes_thresholds_and_multipliers() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    assert constitution.engine_calibration.dca_overvalued_multiplier == Decimal("0.75")
    assert constitution.engine_calibration.p3_strong_buy_pe_5y_pct == 10.0

    # Customize calibration in memory and confirm strategy + diagnostics honor it
    custom = constitution.model_copy(
        update={
            "engine_calibration": constitution.engine_calibration.model_copy(
                update={
                    "dca_overvalued_multiplier": Decimal("0.85"),
                    "valuation_overvalued_pe_pct": 75.0,
                }
            )
        }
    )
    provider = StaticDiagnosticsDataProvider(
        treasury_10y_pct=4.0,
        vix=15.0,
        inputs={
            "VOO": RawDiagnosticsInput(
                symbol="VOO",
                asset_class="ETF",
                current_price=Decimal("500"),
                daily_closes=[450.0 + i * 0.4 for i in range(260)],
                weekly_closes=[450.0 + i * 1.5 for i in range(60)],
                trailing_pe=28.0,
                forward_pe=24.0,
                historical_pe_5y=[18.0, 20.0, 22.0, 25.0, 29.0],
                historical_pe_10y=[17.0, 19.0, 21.0, 25.0, 29.0],
            )
        },
    )
    # 28.0 is at 80% percentile >= 75.0 -> OVERVALUED, and strong technical -> 0.85x multiplier
    diag = run_diagnostics(
        symbols=["VOO"],
        provider=provider,
        as_of=datetime(2026, 12, 1, 16, 0, tzinfo=UTC),
        calibration=custom.engine_calibration,
    )
    # Make VOO underweight (20% vs 35% target) so route_monthly_dca routes funds to VOO
    snap = _build_voo_nvda_snapshot(
        voo_qty=Decimal("40"),
        voo_price=Decimal("500"),
        nvda_qty=Decimal("100"),
        nvda_price=Decimal("100"),
        cash_amt=Decimal("70000"),
    )
    dca = route_monthly_dca(snap, custom, diagnostics=diag)
    voo_line = next(ln for ln in dca.lines if ln.symbol == "VOO")
    assert voo_line.regime_multiplier == Decimal("0.85")


def test_scoped_override_validation_guards_ttl_and_forbidden_rules() -> None:
    with pytest.raises(ValueError, match="180 days"):
        ScopedOverride(
            id="OVR-BAD-TTL",
            symbol="NVDA",
            suppressed_actions=["Trim"],
            reason="Too long",
            created_at=date(2026, 12, 1),
            expires_at=date(2027, 7, 1),
        )

    with pytest.raises(ValueError, match="strictly forbidden"):
        ScopedOverride(
            id="OVR-BAD-P0",
            symbol="NVDA",
            suppressed_actions=["P0"],
            reason="Try silence P0",
            created_at=date(2026, 12, 1),
            expires_at=date(2027, 1, 1),
        )

    with pytest.raises(ValueError, match="at least one"):
        InvalidationTriggers(require_fundamentals_healthy=False)


def test_knowledge_store_graceful_fallback_and_ledger_dedup(tmp_path: Path) -> None:
    missing_store = KnowledgeStore(tmp_path / "does_not_exist")
    assert missing_store.load_overrides() == []
    assert missing_store.load_recommendations() == []
    assert missing_store.load_dossiers() == {}
    assert missing_store.load_lessons() == []

    store = KnowledgeStore(tmp_path / "knowledge")
    entry = RecommendationLedgerEntry(
        rec_id="2026-12-01:VOO",
        as_of_date=date(2026, 12, 1),
        symbol="VOO",
        action="Accumulate",
        resolution_priority="P3",
        rule_code="P3_FAIR_DCA",
        price_at_rec=Decimal("500"),
    )
    assert store.append_recommendations([entry]) == 1
    assert store.append_recommendations([entry]) == 0
    assert len(store.load_recommendations()) == 1


def test_end_to_end_reject_override_suppress_and_wakeup_cycle(tmp_path: Path) -> None:
    """PRD v1.5 PR-3 DoD: reject -> create override -> briefing noise suppression -> auto-wakeup."""
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    kdir = tmp_path / "knowledge"
    journal_path = kdir / "ledger" / "decision_logs.jsonl"

    # Step 1: Reject NVDA P1 trim due to tax timing and create scoped override (max_weight_pct=22%)
    buf = StringIO()
    with patch("sys.stdout", buf):
        rc = cli_main(
            [
                "record-decision",
                "--symbol",
                "NVDA",
                "--state",
                "rejected_with_reason",
                "--recommended-action",
                "Trim",
                "--rule-code",
                "P1_SINGLE_STOCK_CAP",
                "--category",
                "tax_timing",
                "--reason",
                "Wait for long-term cap gains in Jan 2027",
                "--create-override",
                "--expires-at",
                "2027-01-25",
                "--max-weight-pct",
                "22.0",
                "--as-of",
                "2026-12-01",
                "--knowledge-dir",
                str(kdir),
                "--journal",
                str(journal_path),
            ]
        )
    assert rc == 0
    rec_payload = json.loads(buf.getvalue())
    ovr_id = rec_payload["created_override"]["id"]

    store = KnowledgeStore(kdir)
    overrides = store.load_overrides()
    assert len(overrides) == 1

    # Step 2: NVDA weight = 180 * 110 / 100,000 = 19.8% (>15% IPS cap -> Trim, <=22% override max)
    # Price $110 is between Base $100 and Bull $130 -> P3=HOLD, then P1 escalates HOLD -> TRIM.
    snap_ok = _build_voo_nvda_snapshot(
        as_of_date=date(2026, 12, 15),
        nvda_qty=Decimal("180"),
        nvda_price=Decimal("110"),
        voo_qty=Decimal("140"),
        voo_price=Decimal("500"),
        cash_amt=Decimal("10200"),
    )
    theses = {
        "NVDA": ThesisRecord(
            symbol="NVDA",
            status=FundamentalsStatus.HEALTHY,
            last_reviewed=date(2026, 12, 1),
        )
    }
    vals = {
        "NVDA": ValuationAnchor(
            symbol="NVDA",
            bear_value=Decimal("80"),
            base_value=Decimal("100"),
            bull_value=Decimal("130"),
        ),
        "VOO": ValuationAnchor(
            symbol="VOO",
            bear_value=Decimal("450"),
            base_value=Decimal("520"),
            bull_value=Decimal("580"),
        ),
    }

    pdi_ok = evaluate_portfolio_decisions(
        snap_ok,
        constitution,
        theses=theses,
        valuations=vals,
        overrides=overrides,
    )
    nvda_rec = next(r for r in pdi_ok.recommendations if r.symbol == "NVDA")
    # Objective P0-P4 action stays Trim; override suppresses daily noise only
    assert nvda_rec.action == PDIAction.TRIM
    assert nvda_rec.active_override_id == ovr_id

    ctx_ok = build_knowledge_context(store, pdi_ok, constitution, as_of_date=date(2026, 12, 15))
    assert len(ctx_ok.active_overrides) == 1
    assert ctx_ok.woken_overrides == []

    briefing_ok = generate_daily_briefing(
        snap_ok, pdi_ok, constitution, knowledge_context=ctx_ok
    )
    assert briefing_ok.is_no_action is True
    assert "Active Overrides（已认知例外静默中" in briefing_ok.html_body
    assert ovr_id in briefing_ok.html_body

    # Step 3A: Trigger breach -> NVDA weight climbs to 25% (>22% max_weight_pct) -> auto-wakeup!
    snap_breach = _build_voo_nvda_snapshot(
        as_of_date=date(2026, 12, 20),
        nvda_qty=Decimal("250"),
        nvda_price=Decimal("100"),
        voo_qty=Decimal("130"),
        voo_price=Decimal("500"),
        cash_amt=Decimal("10000"),
    )
    pdi_breach = evaluate_portfolio_decisions(
        snap_breach, constitution, theses=theses, valuations=vals, overrides=overrides
    )
    nvda_breach = next(r for r in pdi_breach.recommendations if r.symbol == "NVDA")
    assert nvda_breach.active_override_id is None
    assert "INVALIDATED" in nvda_breach.override_status_note

    ctx_breach = build_knowledge_context(
        store, pdi_breach, constitution, as_of_date=date(2026, 12, 20)
    )
    assert len(ctx_breach.woken_overrides) == 1
    assert ctx_breach.woken_overrides[0].effective_status == OverrideStatus.INVALIDATED
    briefing_breach = generate_daily_briefing(
        snap_breach, pdi_breach, constitution, knowledge_context=ctx_breach
    )
    assert briefing_breach.is_no_action is False
    assert "例外唤醒" in briefing_breach.subject
    assert "Review Triggers" in briefing_breach.html_body

    # Step 3B: Expiration wake-up (after 2027-01-25)
    snap_exp = _build_voo_nvda_snapshot(as_of_date=date(2027, 1, 26))
    pdi_exp = evaluate_portfolio_decisions(
        snap_exp, constitution, theses=theses, valuations=vals, overrides=overrides
    )
    ctx_exp = build_knowledge_context(
        store, pdi_exp, constitution, as_of_date=date(2027, 1, 26)
    )
    assert len(ctx_exp.woken_overrides) == 1
    assert ctx_exp.woken_overrides[0].effective_status == OverrideStatus.EXPIRED

    # Step 3C: Hard safety invariant — P2 INVALIDATED NEVER suppressed even within TTL/weight
    theses_inv = {
        "NVDA": ThesisRecord(
            symbol="NVDA",
            status=FundamentalsStatus.INVALIDATED,
            last_reviewed=date(2026, 12, 10),
        )
    }
    pdi_inv = evaluate_portfolio_decisions(
        snap_ok, constitution, theses=theses_inv, valuations=vals, overrides=overrides
    )
    nvda_inv = next(r for r in pdi_inv.recommendations if r.symbol == "NVDA")
    assert nvda_inv.action == PDIAction.EXIT_REVIEW
    assert nvda_inv.active_override_id is None
