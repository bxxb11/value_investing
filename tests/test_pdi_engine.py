"""Tests for deterministic P0-P4 conflict resolution matrix (PRD §4.2)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from investment_agent.config.constitution import load_constitution
from investment_agent.models.domain import (
    Account,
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
    ResolutionPriority,
    SentimentSignal,
    ThesisRecord,
    ValuationAnchor,
)
from investment_agent.portfolio.snapshot import build_portfolio_snapshot


def _build_test_snapshot(
    *,
    msft_qty: Decimal = Decimal("50"),
    msft_price: Decimal = Decimal("400"),
    cash_amt: Decimal = Decimal("80000"),
    stale_price: bool = False,
):
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    price_date = date(2026, 11, 20) if stale_price else date(2026, 11, 27)
    acct = Account(account_id="robinhood_RH-1", broker=Broker.ROBINHOOD)
    pos = [
        Position(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            symbol="MSFT",
            asset_type=AssetType.EQUITY,
            quantity=msft_qty,
            average_cost=Decimal("350"),
            market_price=msft_price,
            market_value=msft_qty * msft_price,
            as_of=as_of,
            source="test",
        )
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
    prices = [MarketPrice(symbol="MSFT", price_date=price_date, close_price=msft_price)]
    return build_portfolio_snapshot(
        accounts=[acct],
        positions=pos,
        cash_balances=cash,
        market_prices=prices,
        as_of=as_of,
        reference_date=date(2026, 11, 27),
    )


def test_p0_blocks_recommendations_on_stale_price() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _build_test_snapshot(stale_price=True)
    result = evaluate_portfolio_decisions(snap, constitution)
    assert result.blocked_by_dq is True
    assert result.recommendations == []
    assert any("PRICE_STALE" in r for r in result.dq_block_reasons)


def test_p1_single_stock_cap_vetoes_strong_buy() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # MSFT = 50 * 400 = $20k, cash = $80k -> weight = 20% > 15% cap (price <= bear $420)
    snap = _build_test_snapshot(
        msft_qty=Decimal("50"), msft_price=Decimal("400"), cash_amt=Decimal("80000")
    )
    result = evaluate_portfolio_decisions(
        snap,
        constitution,
        valuations={
            "MSFT": ValuationAnchor(
                symbol="MSFT",
                bear_value=Decimal("420"),
                base_value=Decimal("480"),
                bull_value=Decimal("540"),
            )
        },
        sector_by_symbol={"MSFT": "Technology"},
    )
    rec = result.recommendations[0]
    assert rec.action == PDIAction.HOLD
    assert rec.resolution_priority == ResolutionPriority.P1
    assert "downgraded Strong Buy to Hold" in rec.conflict_resolution_note


def test_p2_invalidated_thesis_forces_exit_despite_deep_discount() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # Weight = 10% (under 15% cap), price = $200 << bear $400, but thesis is INVALIDATED
    snap = _build_test_snapshot(
        msft_qty=Decimal("50"), msft_price=Decimal("200"), cash_amt=Decimal("90000")
    )
    result = evaluate_portfolio_decisions(
        snap,
        constitution,
        theses={"MSFT": ThesisRecord(symbol="MSFT", status=FundamentalsStatus.INVALIDATED)},
        valuations={
            "MSFT": ValuationAnchor(
                symbol="MSFT",
                bear_value=Decimal("400"),
                base_value=Decimal("480"),
                bull_value=Decimal("540"),
            )
        },
        sentiments={"MSFT": SentimentSignal.BULLISH},
    )
    rec = result.recommendations[0]
    assert rec.action == PDIAction.EXIT_REVIEW
    assert rec.resolution_priority == ResolutionPriority.P2


def test_p2_stale_assumptions_forbid_strong_buy() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _build_test_snapshot(
        msft_qty=Decimal("20"), msft_price=Decimal("300"), cash_amt=Decimal("94000")
    )
    result = evaluate_portfolio_decisions(
        snap,
        constitution,
        valuations={
            "MSFT": ValuationAnchor(
                symbol="MSFT",
                bear_value=Decimal("350"),
                base_value=Decimal("450"),
                bull_value=Decimal("520"),
                assumptions_stale=True,
            )
        },
    )
    rec = result.recommendations[0]
    assert rec.action == PDIAction.ACCUMULATE
    assert rec.resolution_priority == ResolutionPriority.P2


def test_p4_sentiment_never_overrides_p3_valuation() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # Price $560 > Bull $540 -> P3 = Trim, even with bullish sentiment
    snap = _build_test_snapshot(
        msft_qty=Decimal("20"), msft_price=Decimal("560"), cash_amt=Decimal("88800")
    )
    result = evaluate_portfolio_decisions(
        snap,
        constitution,
        valuations={
            "MSFT": ValuationAnchor(
                symbol="MSFT",
                bear_value=Decimal("400"),
                base_value=Decimal("480"),
                bull_value=Decimal("540"),
            )
        },
        sentiments={"MSFT": SentimentSignal.BULLISH},
    )
    rec = result.recommendations[0]
    assert rec.action == PDIAction.TRIM
    assert rec.resolution_priority == ResolutionPriority.P3
