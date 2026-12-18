"""Tests for PRD v1.6 Dossier Contract, ScopedOverride guardrails, and 30d observation."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.config.constitution import load_constitution
from investment_agent.knowledge import (
    InvalidationTriggers,
    KnowledgeStore,
    OverrideStatus,
    RejectionCategory,
    ScopedOverride,
    build_knowledge_context,
    evaluate_override_for_recommendation,
)
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import SatelliteGateStatus
from investment_agent.portfolio.snapshot import build_portfolio_snapshot


def _make_equity_snapshot(
    *,
    symbol: str = "MCD",
    price: Decimal = Decimal("250"),
    qty: Decimal = Decimal("40"),
    cash: Decimal = Decimal("90000"),
    basis_date: str = "2026-11-27",
):
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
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
        asset_type=AssetType.EQUITY,
        quantity=qty,
        average_cost=price,
        cost_basis=qty * price,
        market_price=price,
        market_value=qty * price,
        as_of=as_of,
        source="test",
    )
    cash_bal = CashBalance(
        account_id="robinhood_taxable",
        broker="robinhood",
        amount=cash,
        as_of=as_of,
        source="test",
    )
    mp = MarketPrice(
        symbol=symbol,
        price_date=date(2026, 11, 27),
        close_price=price,
        currency="USD",
        source="test",
    )
    snap = build_portfolio_snapshot(
        accounts=[acct],
        positions=[pos],
        cash_balances=[cash_bal],
        market_prices=[mp],
        reference_date=date(2026, 11, 27),
        as_of=as_of,
    )
    snap.broker_basis_dates = {"robinhood": basis_date}
    return snap


def test_scoped_override_guards_ttl_and_forbids_circuit_breaker() -> None:
    with pytest.raises(ValueError, match="180 days"):
        ScopedOverride(
            id="ov-too-long",
            symbol="MCD",
            suppressed_actions=["YELLOW_ANTI_FOMO"],
            reason="Too long",
            created_at=date(2026, 1, 1),
            expires_at=date(2026, 9, 1),
        )

    with pytest.raises(ValueError, match="CIRCUIT_BREAKER_HOLD"):
        ScopedOverride(
            id="ov-cb",
            symbol="MCD",
            suppressed_actions=["CIRCUIT_BREAKER_HOLD"],
            reason="Should fail",
            created_at=date(2026, 11, 1),
            expires_at=date(2026, 12, 1),
        )


def test_dossier_frontmatter_contract_roundtrip_and_circuit_breaker_wakeup(tmp_path: Path) -> None:
    store = KnowledgeStore(tmp_path)
    dossiers_dir = tmp_path / "dossiers"
    dossiers_dir.mkdir(parents=True)
    (dossiers_dir / "MCD.md").write_text(
        """---
ticker: "MCD"
asset_track: "SATELLITE_STOCK"
status: "healthy"
profit_engine: "Franchised royalties & rent (>= 80% operating income)"
effective_window_start: "2018-Q1"
window_locked_in_dossier: true
primary_gate_metric: "P/FCF"
percentile_confidence: "HIGH"
buy_zone_price: 260.0
business_cyclicality: "STABLE_COMPOUNDER"
circuit_breaker_flags: []
unfreeze_conditions: []
research_signal: "GREEN_BUY_ZONE"
last_reviewed: "2026-11-20"
valid_until: "2027-02-20"
---
# MCD
## 1. 一句话核心论点
全球特许经营现金牛。
""",
        encoding="utf-8",
    )

    loaded = store.load_dossiers()
    assert "MCD" in loaded
    assert loaded["MCD"].buy_zone_price == Decimal("260.0")
    assert loaded["MCD"].percentile_confidence == "HIGH"
    assert loaded["MCD"].primary_gate_metric == "P/FCF"
    assert loaded["MCD"].window_locked_in_dossier is True
    assert loaded["MCD"].valid_until == date(2027, 2, 20)
    assert loaded["MCD"].circuit_breaker_flags == []

    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _make_equity_snapshot(symbol="MCD", price=Decimal("250"))

    ov = ScopedOverride(
        id="ov-mcd-1",
        symbol="MCD",
        suppressed_actions=["GREEN_BUY_ZONE"],
        reason="Waiting for next paycheck",
        rejection_category=RejectionCategory.LIQUIDITY_NEED,
        created_at=date(2026, 11, 20),
        expires_at=date(2026, 12, 20),
        invalidation_triggers=InvalidationTriggers(price_below=Decimal("220")),
    )
    store.append_override(ov)

    pdi = evaluate_portfolio_decisions(snap, constitution, dossiers=loaded, overrides=[ov])
    rec = pdi.recommendations[0]
    assert rec.satellite_gate == SatelliteGateStatus.GREEN_BUY_ZONE
    assert rec.active_override_id == "ov-mcd-1"

    ctx = build_knowledge_context(store, pdi, constitution, as_of_date=date(2026, 11, 27))
    assert len(ctx.active_overrides) == 1

    # Now add a circuit breaker flag -> override MUST wake up / invalidate
    loaded["MCD"].circuit_breaker_flags = ["ICFR 重大内控缺陷"]
    pdi_cb = evaluate_portfolio_decisions(snap, constitution, dossiers=loaded, overrides=[ov])
    rec_cb = pdi_cb.recommendations[0]
    assert rec_cb.satellite_gate == SatelliteGateStatus.CIRCUIT_BREAKER_HOLD
    assert rec_cb.active_override_id is None
    ev = evaluate_override_for_recommendation(ov, rec_cb, as_of_date=date(2026, 11, 27))
    assert ev.effective_status == OverrideStatus.INVALIDATED


def test_30d_stale_broker_downgrades_briefing_to_observation_mode() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _make_equity_snapshot(symbol="MCD", price=Decimal("250"), basis_date="2026-10-01")
    pdi = evaluate_portfolio_decisions(snap, constitution, dossiers={})
    doc = generate_daily_briefing(snap, pdi, constitution)
    assert "观察模式" in doc.subject
    assert "观察暂停" in doc.text_body
