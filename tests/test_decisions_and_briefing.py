"""Tests for Pre-Trade Challenge, three-state decision journal, and daily briefing."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from investment_agent.briefing.email_sender import EmailConfig, send_briefing_email
from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.config.constitution import load_constitution
from investment_agent.decisions.challenge import generate_pre_trade_challenge
from investment_agent.decisions.journal import (
    DecisionLog,
    DecisionState,
    JsonlDecisionJournal,
)
from investment_agent.models.domain import Account, AssetType, Broker, CashBalance, Position
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import ValuationAnchor
from investment_agent.portfolio.snapshot import build_portfolio_snapshot


def _healthy_snapshot(voo_price: Decimal = Decimal("530")):
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    acct = Account(account_id="robinhood_RH-1", broker=Broker.ROBINHOOD)
    pos = [
        Position(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            symbol="VOO",
            asset_type=AssetType.ETF,
            quantity=Decimal("100"),
            average_cost=Decimal("470"),
            market_price=voo_price,
            market_value=Decimal("100") * voo_price,
            as_of=as_of,
            source="test",
        )
    ]
    cash = [
        CashBalance(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            amount=Decimal("10000"),
            as_of=as_of,
            source="test",
        )
    ]
    return build_portfolio_snapshot(accounts=[acct], positions=pos, cash_balances=cash, as_of=as_of)


def test_pre_trade_challenge_and_three_state_journal(tmp_path: Path) -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _healthy_snapshot()
    challenge = generate_pre_trade_challenge(
        symbol="VOO",
        proposed_action="Buy $1,300 monthly DCA",
        snapshot=snap,
        constitution=constitution,
        valuation=ValuationAnchor(
            symbol="VOO",
            bear_value=Decimal("460"),
            base_value=Decimal("540"),
            bull_value=Decimal("600"),
        ),
    )
    assert len(challenge.questions) == 5
    assert "RECOMMEND_ONLY" in challenge.ips_alignment_notes[0]

    with pytest.raises(ValueError, match="executed_price"):
        DecisionLog(symbol="VOO", decision_state=DecisionState.EXECUTED_AND_RECORDED)

    with pytest.raises(ValueError, match="reminder_condition"):
        DecisionLog(symbol="VOO", decision_state=DecisionState.DEFERRED_WITH_REMINDER)

    with pytest.raises(ValueError, match="rejection_reason"):
        DecisionLog(symbol="VOO", decision_state=DecisionState.REJECTED_WITH_REASON)

    journal = JsonlDecisionJournal(tmp_path / "decisions.jsonl")
    journal.append(
        DecisionLog(
            symbol="VOO",
            decision_state=DecisionState.EXECUTED_AND_RECORDED,
            executed_price=Decimal("530.00"),
            executed_quantity=Decimal("2.45"),
        )
    )
    assert len(journal.list_all()) == 1


def test_no_action_briefing_vs_decision_card_and_email_send() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _healthy_snapshot(voo_price=Decimal("530"))
    # Core ETF (VOO) stays Hold / No Action Required under PRD v1.6 protection
    pdi_no_action = evaluate_portfolio_decisions(snap, constitution)
    doc_ok = generate_daily_briefing(snap, pdi_no_action, constitution)
    assert doc_ok.is_no_action is True
    assert "No Action Required" in doc_ok.text_body
    assert "$1300/monthly" in doc_ok.text_body

    # Satellite equity below dynamic-window 30th-pct buy_zone_price -> GREEN_BUY_ZONE escalates
    from investment_agent.knowledge.models import DossierSummary
    from investment_agent.models.domain import AssetType

    snap_sat = _healthy_snapshot(voo_price=Decimal("530"))
    snap_sat.aggregated_positions[0].symbol = "MCD"
    snap_sat.aggregated_positions[0].asset_type = AssetType.EQUITY
    snap_sat.aggregated_positions[0].market_price = Decimal("250")
    pdi_buy = evaluate_portfolio_decisions(
        snap_sat,
        constitution,
        dossiers={
            "MCD": DossierSummary(
                symbol="MCD",
                status="healthy",
                percentile_confidence="HIGH",
                buy_zone_price=Decimal("260"),
                last_reviewed=date(2026, 11, 20),
            )
        },
    )
    doc_card = generate_daily_briefing(snap_sat, pdi_buy, constitution)
    assert doc_card.is_no_action is False
    assert "GREEN_BUY_ZONE" in doc_card.text_body

    cfg = EmailConfig(
        to_address="investor@example.com",
        username="bot@example.com",
        password="app-password",
    )
    assert send_briefing_email(doc_card, cfg, dry_run=True) is False

    mock_smtp = MagicMock()
    with patch("smtplib.SMTP", return_value=mock_smtp):
        assert send_briefing_email(doc_card, cfg, dry_run=False) is True
        mock_smtp.__enter__.return_value.send_message.assert_called_once()


def test_daily_briefing_noise_filtering_delta_and_reminders() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _healthy_snapshot(voo_price=Decimal("530"))
    snap.broker_basis_dates = {"robinhood": "2026-11-20"}

    pdi_calm = evaluate_portfolio_decisions(snap, constitution)
    deferred = [
        DecisionLog(
            symbol="QQQM",
            decision_state=DecisionState.DEFERRED_WITH_REMINDER,
            reminder_condition="Wait for 5% pullback",
        )
    ]
    doc = generate_daily_briefing(
        snap,
        pdi_calm,
        constitution,
        previous_nlv=Decimal("60000"),
        previous_as_of=datetime(2026, 11, 26, 16, 0, tzinfo=UTC),
        deferred_decisions=deferred,
    )
    assert doc.is_no_action is True
    assert "[常规巡检]" in doc.subject
    assert "+5.0%" in doc.subject
    assert "Wait for 5% pullback" in doc.html_body
    assert "持仓同步提示" in doc.html_body
    assert "核心大仓位简表" in doc.html_body

    # Verify P1 independent alert banner renders prominently in HTML when triggered
    from investment_agent.models.domain import AssetType

    snap_breach = _healthy_snapshot(voo_price=Decimal("530"))
    snap_breach.aggregated_positions[0].symbol = "NVDA"
    snap_breach.aggregated_positions[0].asset_type = AssetType.EQUITY
    pdi_breach = evaluate_portfolio_decisions(snap_breach, constitution)
    doc_breach = generate_daily_briefing(snap_breach, pdi_breach, constitution)
    assert "P1 硬风控独立告警条" in doc_breach.html_body
    assert "SINGLE_STOCK_CAP" in doc_breach.html_body


def test_daily_briefing_includes_per_account_breakdown_and_roth_ira() -> None:
    from investment_agent.models.domain import (
        AccountType,
        AssetType,
        Broker,
        CashBucket,
        MarketPrice,
    )

    constitution = load_constitution("config/investment_constitution.yaml")
    ts = datetime(2026, 12, 19, 14, 0, tzinfo=UTC)
    accounts = [
        Account(
            account_id="robinhood_IND-101",
            broker=Broker.ROBINHOOD,
            account_name="Robinhood Individual (IND-101)",
            account_type=AccountType.TAXABLE,
        ),
        Account(
            account_id="robinhood_ROTH-202",
            broker=Broker.ROBINHOOD,
            account_name="Robinhood Roth IRA (ROTH-202)",
            account_type=AccountType.ROTH_IRA,
        ),
    ]
    positions = [
        Position(
            account_id="robinhood_IND-101",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="VOO",
            asset_type=AssetType.ETF,
            quantity=Decimal("100"),
            average_cost=Decimal("480"),
            market_price=Decimal("530"),
            market_value=Decimal("53000"),
            unrealized_pnl=Decimal("5000"),
            as_of=ts,
            source="test",
        ),
        Position(
            account_id="robinhood_ROTH-202",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.ROTH_IRA,
            symbol="SCHD",
            asset_type=AssetType.ETF,
            quantity=Decimal("200"),
            average_cost=Decimal("75"),
            market_price=Decimal("80"),
            market_value=Decimal("16000"),
            unrealized_pnl=Decimal("1000"),
            as_of=ts,
            source="test",
        ),
    ]
    cash = [
        CashBalance(
            account_id="robinhood_IND-101",
            broker=Broker.ROBINHOOD,
            bucket=CashBucket.UNCLASSIFIED_CASH,
            symbol="CASH",
            amount=Decimal("7000"),
            as_of=ts,
            source="test",
        ),
        CashBalance(
            account_id="robinhood_ROTH-202",
            broker=Broker.ROBINHOOD,
            bucket=CashBucket.UNCLASSIFIED_CASH,
            symbol="CASH",
            amount=Decimal("4000"),
            as_of=ts,
            source="test",
        ),
    ]
    prices = [
        MarketPrice(symbol="VOO", price_date=ts.date(), close_price=Decimal("530")),
        MarketPrice(symbol="SCHD", price_date=ts.date(), close_price=Decimal("80")),
    ]
    snap = build_portfolio_snapshot(
        accounts=accounts,
        positions=positions,
        cash_balances=cash,
        market_prices=prices,
        as_of=ts,
        reference_date=ts.date(),
    )
    pdi_res = evaluate_portfolio_decisions(snap, constitution)
    doc = generate_daily_briefing(snap, pdi_res, constitution)

    # Combined summary: $53k + $16k + $7k + $4k = $80,000.00
    assert "$80,000.00" in doc.html_body
    # Per-account breakdown: Taxable ($60,000.00, 75.0%) & Roth IRA ($20,000.00, 25.0%)
    assert "分账户概览与持仓明细" in doc.html_body
    assert "Robinhood Individual (IND-101)" in doc.html_body
    assert "$60,000.00" in doc.html_body
    assert "Robinhood Roth IRA (ROTH-202)" in doc.html_body
    assert "Roth IRA" in doc.html_body
    assert "$20,000.00" in doc.html_body
    assert "SCHD" in doc.html_body
    assert "Robinhood Roth IRA (ROTH-202) [Roth IRA]: 净值 $20,000.00 (25.0%)" in doc.text_body


def test_daily_briefing_watchlist_and_prd_v1_8_wakeups() -> None:
    from investment_agent.data_sources.market_data import fetch_core_index_valuations
    from investment_agent.knowledge.models import DossierSummary
    from investment_agent.pdi.models import SatelliteGateStatus

    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _healthy_snapshot(voo_price=Decimal("530"))
    etf_vals = fetch_core_index_valuations(offline=True)

    d_watch = DossierSummary(
        symbol="MCD",
        status="healthy",
        asset_track="SATELLITE_STOCK",
        percentile_confidence="HIGH",
        buy_zone_price=Decimal("260"),
        starter_buy_price=Decimal("290"),
        fair_value_mid_price=Decimal("310"),
        trim_zone_price=Decimal("380"),
        estimated_5y_irr_pct=Decimal("12.0"),
        last_reviewed=date(2026, 11, 20),
        valid_until=date(2027, 2, 20),
    )

    # 1. Watchlist GREEN_STARTER wakes briefing + renders Watchlist card & 4 Display-Only ETFs
    pdi_wl = evaluate_portfolio_decisions(
        snap,
        constitution,
        dossiers={"MCD": d_watch},
        watchlist_prices={"MCD": Decimal("275")},
    )
    doc_wl = generate_daily_briefing(
        snap, pdi_wl, constitution, index_valuations=etf_vals
    )
    assert doc_wl.is_no_action is False
    assert "🔭 观察池守夜" in doc_wl.html_body
    assert "MCD" in doc_wl.html_body
    assert "Display-Only" in doc_wl.html_body
    assert "SCHD" in doc_wl.html_body and "VXUS" in doc_wl.html_body

    # 2. EXIT_KILL_CRITERIA on watchlist wakes briefing
    d_exit = d_watch.model_copy(
        update={
            "kill_criteria_triggered": True,
            "kill_criteria_reasons": ["Franchise moat eroded"],
        }
    )
    pdi_exit = evaluate_portfolio_decisions(
        snap,
        constitution,
        dossiers={"MCD": d_exit},
        watchlist_prices={"MCD": Decimal("275")},
    )
    doc_exit = generate_daily_briefing(snap, pdi_exit, constitution)
    assert doc_exit.is_no_action is False

    # 3. PROFIT_TAKE_TRIM wakes briefing
    pdi_trim = pdi_wl.model_copy(
        update={
            "recommendations": [
                r.model_copy(
                    update={"satellite_gate": SatelliteGateStatus.PROFIT_TAKE_TRIM}
                )
                if r.symbol == "MCD"
                else r
                for r in pdi_wl.recommendations
            ]
        }
    )
    doc_trim = generate_daily_briefing(snap, pdi_trim, constitution)
    assert doc_trim.is_no_action is False



