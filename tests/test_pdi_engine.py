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
        theses={
            "MSFT": ThesisRecord(
                symbol="MSFT",
                status=FundamentalsStatus.HEALTHY,
                as_of=date(2026, 11, 27),
            )
        },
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


def test_p1_single_stock_cap_never_downgrades_p2_exit_review() -> None:
    """Regression test for Code Audit #1: P1 must inspect post-P2 action, not p3_action."""
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # Weight = 50 * 400 / 100,000 = 20% > 15% cap; price $400 between Base & Bull (P3=HOLD)
    snap = _build_test_snapshot(
        msft_qty=Decimal("50"), msft_price=Decimal("400"), cash_amt=Decimal("80000")
    )
    result = evaluate_portfolio_decisions(
        snap,
        constitution,
        theses={"MSFT": ThesisRecord(symbol="MSFT", status=FundamentalsStatus.INVALIDATED)},
        valuations={
            "MSFT": ValuationAnchor(
                symbol="MSFT",
                bear_value=Decimal("300"),
                base_value=Decimal("380"),
                bull_value=Decimal("450"),
            )
        },
        sector_by_symbol={"MSFT": "Technology"},
    )
    rec = result.recommendations[0]
    assert rec.action == PDIAction.EXIT_REVIEW
    assert rec.resolution_priority == ResolutionPriority.P2
    assert "thesis invalidated" in rec.conflict_resolution_note


def test_p1_veto_conflict_note_reflects_post_p2_capped_action() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # Weight = 20% > 15% cap, price $300 <= bear $350 (P3=Strong Buy),
    # stale -> P2 caps to Accumulate, then P1 vetoes Accumulate -> Hold.
    snap = _build_test_snapshot(
        msft_qty=Decimal("50"), msft_price=Decimal("300"), cash_amt=Decimal("60000")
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
    assert rec.action == PDIAction.HOLD
    assert rec.resolution_priority == ResolutionPriority.P1
    assert "downgraded Accumulate to Hold" in rec.conflict_resolution_note


def test_p2_missing_or_stale_thesis_caps_equity_strong_buy() -> None:
    """Code Audit #3: missing/stale ThesisRecord or outdated review blocks Strong Buy."""
    from investment_agent.data_sources.sec_edgar import FundamentalSummary

    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # Weight = 6% (under 15% cap), price $300 <= Bear $350 (P3 = Strong Buy)
    snap = _build_test_snapshot(
        msft_qty=Decimal("20"), msft_price=Decimal("300"), cash_amt=Decimal("94000")
    )
    val = {
        "MSFT": ValuationAnchor(
            symbol="MSFT",
            bear_value=Decimal("350"),
            base_value=Decimal("450"),
            bull_value=Decimal("520"),
        )
    }

    # 1. Missing ThesisRecord -> assumptions_stale=True, capped at Accumulate
    res_missing = evaluate_portfolio_decisions(snap, constitution, valuations=val)
    rec_missing = res_missing.recommendations[0]
    assert rec_missing.assumptions_stale is True
    assert rec_missing.action == PDIAction.ACCUMULATE
    assert rec_missing.resolution_priority == ResolutionPriority.P2

    # 2. ThesisRecord > 120 days old -> capped at Accumulate
    res_old = evaluate_portfolio_decisions(
        snap,
        constitution,
        theses={
            "MSFT": ThesisRecord(
                symbol="MSFT",
                status=FundamentalsStatus.HEALTHY,
                last_reviewed=date(2026, 7, 1),
            )
        },
        valuations=val,
    )
    rec_old = res_old.recommendations[0]
    assert rec_old.assumptions_stale is True
    assert rec_old.action == PDIAction.ACCUMULATE

    # 3. ThesisRecord < 120d old, but predates newer SEC 10-Q -> capped at Accumulate
    res_filing = evaluate_portfolio_decisions(
        snap,
        constitution,
        theses={
            "MSFT": ThesisRecord(
                symbol="MSFT",
                status=FundamentalsStatus.HEALTHY,
                last_reviewed=date(2026, 10, 15),
            )
        },
        valuations=val,
        fundamentals_by_symbol={
            "MSFT": FundamentalSummary(
                symbol="MSFT",
                filing_form="10-Q",
                filed_date=date(2026, 11, 5),
                stale=False,
            )
        },
    )
    rec_filing = res_filing.recommendations[0]
    assert rec_filing.assumptions_stale is True
    assert rec_filing.action == PDIAction.ACCUMULATE
    assert any("predates latest SEC 10-Q" in r for r in rec_filing.core_risks)


def test_p2_sec_edgar_red_flags_downgrade_to_watch_and_trigger_review() -> None:
    """Code Audit #3: 2+ consecutive negative FCF quarters -> WATCH + 5-card checkup."""
    from investment_agent.data_sources.sec_edgar import FundamentalSummary

    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _build_test_snapshot(
        msft_qty=Decimal("20"), msft_price=Decimal("300"), cash_amt=Decimal("94000")
    )
    res = evaluate_portfolio_decisions(
        snap,
        constitution,
        theses={
            "MSFT": ThesisRecord(
                symbol="MSFT",
                status=FundamentalsStatus.HEALTHY,
                last_reviewed=date(2026, 11, 20),
            )
        },
        valuations={
            "MSFT": ValuationAnchor(
                symbol="MSFT",
                bear_value=Decimal("350"),
                base_value=Decimal("450"),
                bull_value=Decimal("520"),
            )
        },
        fundamentals_by_symbol={
            "MSFT": FundamentalSummary(
                symbol="MSFT",
                filing_form="10-Q",
                filed_date=date(2026, 11, 10),
                stale=False,
                recent_quarterly_fcf=[Decimal("-120000000"), Decimal("-80000000")],
                consecutive_negative_fcf_quarters=2,
                hard_red_flags=[
                    "Free cash flow negative for 2 consecutive quarters "
                    "($-120,000,000, $-80,000,000)"
                ],
            )
        },
    )
    rec = res.recommendations[0]
    assert rec.fundamentals_status == FundamentalsStatus.WATCH
    assert rec.action == PDIAction.ACCUMULATE
    assert rec.resolution_priority == ResolutionPriority.P2
    assert rec.requires_pre_trade_challenge is True
    assert any("5 格体检卡" in r for r in rec.core_risks)
