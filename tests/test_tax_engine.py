"""Comprehensive tests for Robinhood FIFO tax engine, email card, dashboard, and CLI."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from investment_agent.briefing.dashboard_sync import build_dashboard_payload
from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.cli import main as cli_main
from investment_agent.config.constitution import load_constitution
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    CashBucket,
    MarketPrice,
    Position,
    Transaction,
    TransactionType,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
from investment_agent.tax import (
    CostBasisStatus,
    HoldingTerm,
    analyze_robinhood_taxes,
)


def _mk_tx(
    fp: str,
    *,
    account_id: str = "robinhood_TAX1",
    tx_date: date,
    tx_type: TransactionType,
    symbol: str | None = "AAPL",
    quantity: Decimal | None = Decimal("10"),
    price: Decimal | None = Decimal("100"),
    fees: Decimal = Decimal("0"),
    net_amount: Decimal | None = None,
    broker_tx_id: str | None = None,
    description: str = "",
) -> Transaction:
    if net_amount is None:
        gross = (quantity or Decimal("0")) * (price or Decimal("0"))
        net_amount = -gross if tx_type == TransactionType.BUY else gross
    return Transaction(
        fingerprint=fp,
        account_id=account_id,
        broker=Broker.ROBINHOOD,
        broker_tx_id=broker_tx_id or fp,
        tx_date=tx_date,
        symbol=symbol,
        tx_type=tx_type,
        quantity=quantity,
        price=price,
        fees=fees,
        net_amount=net_amount,
        description=description or tx_type.value.upper(),
        source="test",
    )


def _mk_snapshot(
    *,
    accounts: list[Account] | None = None,
    positions: list[Position] | None = None,
    as_of_day: date = date(2026, 12, 20),
) -> object:
    ts = datetime(as_of_day.year, as_of_day.month, as_of_day.day, 16, 0, tzinfo=UTC)
    accts = accounts or [
        Account(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_name="Robinhood Taxable 1",
            account_type=AccountType.TAXABLE,
        ),
        Account(
            account_id="robinhood_ROTH1",
            broker=Broker.ROBINHOOD,
            account_name="Robinhood Roth IRA",
            account_type=AccountType.ROTH_IRA,
        ),
    ]
    pos_list = positions or []
    prices = [
        MarketPrice(
            symbol=p.symbol,
            price_date=as_of_day,
            close_price=p.market_price or Decimal("100"),
            source="test",
        )
        for p in pos_list
    ]
    return build_portfolio_snapshot(
        accounts=accts,
        positions=pos_list,
        cash_balances=[
            CashBalance(
                account_id=accts[0].account_id,
                broker=accts[0].broker,
                bucket=CashBucket.INVESTABLE_CASH,
                amount=Decimal("5000"),
                as_of=ts,
                source="test",
            )
        ],
        market_prices=prices,
        as_of=ts,
        reference_date=as_of_day,
    )


def test_fifo_leap_year_fees_partial_and_missing_symbol() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _mk_snapshot(as_of_day=date(2026, 12, 20))
    txs = [
        # Leap-year lot: bought 2024-02-29 -> 1-year anniversary 2025-02-28
        # Sold 2025-02-28 => ST; Sold 2025-03-01 => LT
        _mk_tx(
            "b1",
            tx_date=date(2024, 2, 29),
            tx_type=TransactionType.BUY,
            symbol="LEAP",
            quantity=Decimal("10"),
            price=Decimal("100"),
        ),
        _mk_tx(
            "s1",
            tx_date=date(2025, 2, 28),
            tx_type=TransactionType.SELL,
            symbol="LEAP",
            quantity=Decimal("4"),
            price=Decimal("120"),
            fees=Decimal("2"),
        ),
        _mk_tx(
            "s2",
            tx_date=date(2025, 3, 1),
            tx_type=TransactionType.SELL,
            symbol="LEAP",
            quantity=Decimal("6"),
            price=Decimal("130"),
            fees=Decimal("3"),
        ),
        # Partial match & missing symbol in 2026
        _mk_tx(
            "b_msft",
            tx_date=date(2025, 1, 10),
            tx_type=TransactionType.BUY,
            symbol="MSFT",
            quantity=Decimal("5"),
            price=Decimal("400"),
        ),
        _mk_tx(
            "s_msft",
            tx_date=date(2026, 6, 10),
            tx_type=TransactionType.SELL,
            symbol="MSFT",
            quantity=Decimal("8"),
            price=Decimal("450"),
            fees=Decimal("4"),
        ),
        _mk_tx(
            "s_null",
            tx_date=date(2026, 7, 1),
            tx_type=TransactionType.SELL,
            symbol=None,
            quantity=Decimal("2"),
            price=Decimal("50"),
        ),
    ]

    # Verify 2025 leap-year ST vs LT boundary
    rep_2025 = analyze_robinhood_taxes(
        snap, txs, constitution, tax_year=2025, as_of_date=date(2025, 12, 31)
    )
    assert rep_2025.ytd_sell_count == 2
    assert rep_2025.realized_st_gain_loss_usd == Decimal("78.00")  # (4*120 - 2) - 4*100
    assert rep_2025.realized_lt_gain_loss_usd == Decimal("177.00")  # (6*130 - 3) - 6*100
    by_dt = {s.tx_date: s for s in rep_2025.realized_sales}
    assert by_dt[date(2025, 2, 28)].holding_term == HoldingTerm.SHORT_TERM
    assert by_dt[date(2025, 3, 1)].holding_term == HoldingTerm.LONG_TERM

    # Verify 2026 partial match & missing symbol never fabricate $0 cost
    rep_2026 = analyze_robinhood_taxes(
        snap, txs, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    assert rep_2026.has_incomplete_data is True
    assert rep_2026.ytd_sell_count == 2
    by_sym = {s.symbol: s for s in rep_2026.realized_sales}
    assert by_sym["MSFT"].basis_status == CostBasisStatus.PARTIAL
    assert by_sym["MSFT"].unmatched_quantity == Decimal("3")
    # net_proceeds = 3600 - 4 = 3596; matched 5/8 = 2247.50; cost = 2000 => LT gain = 247.50
    assert by_sym["MSFT"].long_term_gain_loss_usd == Decimal("247.50")
    assert by_sym[None].basis_status == CostBasisStatus.MISSING_SYMBOL
    assert by_sym[None].cost_basis_usd is None
    assert any(a.code == "DATA_SYNC_REQUIRED" for a in rep_2026.actions)


def test_schedule_d_netting_all_three_regimes() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    ts = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
    positions = [
        Position(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="OKLL",
            asset_type=AssetType.ETF,
            quantity=Decimal("10"),
            average_cost=Decimal("200"),
            market_price=Decimal("50"),
            market_value=Decimal("500"),
            as_of=ts,
            source="test",
        ),
        Position(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="TQQQ",
            asset_type=AssetType.ETF,
            quantity=Decimal("10"),
            average_cost=Decimal("40"),
            market_price=Decimal("100"),
            market_value=Decimal("1000"),
            as_of=ts,
            source="test",
        ),
    ]
    snap = _mk_snapshot(positions=positions, as_of_day=date(2026, 12, 20))

    # Regime A: Net Gain > 0 (+5000 ST)
    txs_gain = [
        _mk_tx("bg", tx_date=date(2026, 1, 5), tx_type=TransactionType.BUY, symbol="NVDA",
               quantity=Decimal("50"), price=Decimal("100")),
        _mk_tx("sg", tx_date=date(2026, 5, 5), tx_type=TransactionType.SELL, symbol="NVDA",
               quantity=Decimal("50"), price=Decimal("200")),
    ]
    rep_a = analyze_robinhood_taxes(
        snap, txs_gain, constitution, tax_year=2026, as_of_date=date(2026, 12, 20),
        short_term_tax_rate_pct=Decimal("35"), long_term_tax_rate_pct=Decimal("20"),
    )
    assert rep_a.net_realized_gain_loss_usd == Decimal("5000.00")
    assert rep_a.estimated_tax_owed_usd == Decimal("1750.00")
    assert rep_a.loss_harvest_needed_to_break_even_usd == Decimal("5000.00")
    assert rep_a.loss_harvest_target_for_max_3k_usd == Decimal("8000.00")
    assert rep_a.remaining_3k_deduction_headroom_usd == Decimal("3000.00")
    assert any(a.code == "OFFSET_REALIZED_GAINS" for a in rep_a.actions)
    assert any(a.code == "ESTIMATED_TAX_RESERVE" for a in rep_a.actions)
    # Available loss = 1500 (OKLL), offsets ST @ 35% => $525.00
    assert rep_a.max_potential_tax_saving_usd == Decimal("525.00")

    # Regime B: Net Loss between -$3,000 and $0 (-1200 ST)
    txs_mid = [
        _mk_tx("bm", tx_date=date(2026, 1, 5), tx_type=TransactionType.BUY, symbol="AMD",
               quantity=Decimal("20"), price=Decimal("160")),
        _mk_tx("sm", tx_date=date(2026, 5, 5), tx_type=TransactionType.SELL, symbol="AMD",
               quantity=Decimal("20"), price=Decimal("100")),
    ]
    rep_b = analyze_robinhood_taxes(
        snap, txs_mid, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    assert rep_b.net_realized_gain_loss_usd == Decimal("-1200.00")
    assert rep_b.estimated_tax_owed_usd == Decimal("0.00")
    assert rep_b.ordinary_income_deduction_used_usd == Decimal("1200.00")
    assert rep_b.remaining_3k_deduction_headroom_usd == Decimal("1800.00")
    assert rep_b.loss_harvest_target_for_max_3k_usd == Decimal("1800.00")
    assert rep_b.projected_loss_carryforward_next_year_usd == Decimal("0.00")

    # Regime C: Net Loss < -$3,000 (-5500 ST) -> $2500 tax-free gain budget for TQQQ cleanup
    txs_big = [
        _mk_tx("bb", tx_date=date(2026, 1, 5), tx_type=TransactionType.BUY, symbol="INTC",
               quantity=Decimal("100"), price=Decimal("80")),
        _mk_tx("sb", tx_date=date(2026, 5, 5), tx_type=TransactionType.SELL, symbol="INTC",
               quantity=Decimal("100"), price=Decimal("25")),
    ]
    rep_c = analyze_robinhood_taxes(
        snap, txs_big, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    assert rep_c.ordinary_income_deduction_used_usd == Decimal("3000.00")
    assert rep_c.remaining_3k_deduction_headroom_usd == Decimal("0.00")
    assert rep_c.projected_loss_carryforward_next_year_usd == Decimal("2500.00")
    assert rep_c.tax_free_gain_budget_usd == Decimal("2500.00")
    assert rep_c.prohibited_unrealized_gains_usd == Decimal("600.00")
    assert any(a.code == "TAX_FREE_PROHIBITED_CLEANUP" for a in rep_c.actions)


def test_wash_sale_positive_ira_permanent_and_no_false_positive() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _mk_snapshot(as_of_day=date(2026, 12, 20))

    # 1. Taxable repurchase within +30d -> wash sale flagged
    txs_pos = [
        _mk_tx("b1", tx_date=date(2026, 1, 10), tx_type=TransactionType.BUY, symbol="XYZ",
               quantity=Decimal("10"), price=Decimal("100")),
        _mk_tx("s1", tx_date=date(2026, 3, 1), tx_type=TransactionType.SELL, symbol="XYZ",
               quantity=Decimal("10"), price=Decimal("80")),
        _mk_tx("b2", tx_date=date(2026, 3, 15), tx_type=TransactionType.BUY, symbol="XYZ",
               quantity=Decimal("10"), price=Decimal("82")),
    ]
    rep_pos = analyze_robinhood_taxes(
        snap, txs_pos, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    assert rep_pos.wash_sale_count == 1
    assert rep_pos.wash_sale_ira_permanent_count == 0
    assert rep_pos.wash_sale_flagged_loss_usd == Decimal("200.00")

    # 2. Cross-account Roth IRA buy within -30d -> permanent IRA disallowance
    txs_ira = [
        _mk_tx("bi1", account_id="robinhood_TAX1", tx_date=date(2025, 10, 1),
               tx_type=TransactionType.BUY, symbol="QQQM", quantity=Decimal("5"),
               price=Decimal("200")),
        _mk_tx("bi_roth", account_id="robinhood_ROTH1", tx_date=date(2026, 6, 1),
               tx_type=TransactionType.BUY, symbol="QQQM", quantity=Decimal("5"),
               price=Decimal("180")),
        _mk_tx("si1", account_id="robinhood_TAX1", tx_date=date(2026, 6, 15),
               tx_type=TransactionType.SELL, symbol="QQQM", quantity=Decimal("5"),
               price=Decimal("170")),
    ]
    rep_ira = analyze_robinhood_taxes(
        snap, txs_ira, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    assert rep_ira.wash_sale_count == 1
    assert rep_ira.wash_sale_ira_permanent_count == 1
    assert rep_ira.realized_sales[0].wash_sale_ira_permanent is True

    # 3. Buy 100 Day 1, sell ALL 100 Day 10, no other buy -> NO false positive
    txs_clean = [
        _mk_tx("bc1", tx_date=date(2026, 4, 1), tx_type=TransactionType.BUY, symbol="CLEAN",
               quantity=Decimal("100"), price=Decimal("50")),
        _mk_tx("sc1", tx_date=date(2026, 4, 10), tx_type=TransactionType.SELL, symbol="CLEAN",
               quantity=Decimal("100"), price=Decimal("40")),
    ]
    rep_clean = analyze_robinhood_taxes(
        snap, txs_clean, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    assert rep_clean.wash_sale_count == 0
    assert rep_clean.realized_sales[0].wash_sale_suspected is False


def test_harvest_priority_cross_broker_fidelity_missing_tx_and_approaching_lt() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    ts = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
    accounts = [
        Account(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_name="RH Taxable 1",
            account_type=AccountType.TAXABLE,
        ),
        Account(
            account_id="robinhood_TAX2",
            broker=Broker.ROBINHOOD,
            account_name="RH Taxable 2",
            account_type=AccountType.TAXABLE,
        ),
        Account(
            account_id="fidelity_TAX1",
            broker=Broker.FIDELITY,
            account_name="Fidelity Taxable",
            account_type=AccountType.TAXABLE,
        ),
    ]
    positions = [
        Position(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="SOFI",
            asset_type=AssetType.EQUITY,
            quantity=Decimal("100"),
            average_cost=Decimal("25"),
            market_price=Decimal("15"),
            market_value=Decimal("1500"),
            as_of=ts,
            source="test",
        ),
        Position(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="NASA",
            asset_type=AssetType.ETF,
            quantity=Decimal("50"),
            average_cost=Decimal("30"),
            market_price=Decimal("20"),
            market_value=Decimal("1000"),
            as_of=ts,
            source="test",
        ),
        Position(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="NVDA",
            asset_type=AssetType.EQUITY,
            quantity=Decimal("10"),
            average_cost=Decimal("100"),
            market_price=Decimal("150"),
            market_value=Decimal("1500"),
            as_of=ts,
            source="test",
        ),
        Position(
            account_id="robinhood_TAX2",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="PYPL",
            asset_type=AssetType.EQUITY,
            quantity=Decimal("10"),
            average_cost=Decimal("80"),
            market_price=Decimal("60"),
            market_value=Decimal("600"),
            as_of=ts,
            source="test",
        ),
        Position(
            account_id="fidelity_TAX1",
            broker=Broker.FIDELITY,
            account_type=AccountType.TAXABLE,
            symbol="SOFI",
            asset_type=AssetType.EQUITY,
            quantity=Decimal("5"),
            average_cost=Decimal("20"),
            market_price=Decimal("15"),
            market_value=Decimal("75"),
            as_of=ts,
            source="test",
        ),
    ]
    snap = _mk_snapshot(accounts=accounts, positions=positions, as_of_day=date(2026, 12, 20))
    txs = [
        # Recent buy in TAX1 creates prospective wash-sale risk on SOFI
        _mk_tx("b_sofi", account_id="robinhood_TAX1", tx_date=date(2026, 12, 5),
               tx_type=TransactionType.BUY, symbol="SOFI", quantity=Decimal("10"),
               price=Decimal("16")),
        # Approaching LT lot: bought 2026-01-15 -> LT on 2027-01-16 (27 days remaining)
        _mk_tx("b_nvda", account_id="robinhood_TAX1", tx_date=date(2026, 1, 15),
               tx_type=TransactionType.BUY, symbol="NVDA", quantity=Decimal("10"),
               price=Decimal("100")),
    ]

    rep = analyze_robinhood_taxes(
        snap, txs, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    # Prohibited loser NASA must rank ahead of satellite loser SOFI
    assert rep.harvest_candidates[0].symbol == "NASA"
    assert rep.harvest_candidates[0].priority_rank == 1
    sofi_cand = next(c for c in rep.harvest_candidates if c.symbol == "SOFI")
    assert sofi_cand.wash_sale_risk is True
    assert sofi_cand.cross_broker_held_in_fidelity is True

    # TAX2 has snapshot positions but zero transactions
    assert "robinhood_TAX2" in rep.taxable_accounts_missing_tx_history
    assert rep.has_incomplete_data is True

    # Approaching LT lot detected
    assert len(rep.approaching_long_term_lots) == 1
    assert rep.approaching_long_term_lots[0].symbol == "NVDA"
    assert rep.approaching_long_term_lots[0].days_remaining == 27


def test_email_briefing_dashboard_payload_and_tax_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    ts = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
    positions = [
        Position(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="OKLL",
            asset_type=AssetType.ETF,
            quantity=Decimal("10"),
            average_cost=Decimal("200"),
            market_price=Decimal("50"),
            market_value=Decimal("500"),
            as_of=ts,
            source="test",
        )
    ]
    snap = _mk_snapshot(positions=positions, as_of_day=date(2026, 12, 20))
    txs = [
        _mk_tx("bg", tx_date=date(2026, 1, 5), tx_type=TransactionType.BUY, symbol="AAPL",
               quantity=Decimal("10"), price=Decimal("150")),
        _mk_tx("sg", tx_date=date(2026, 5, 5), tx_type=TransactionType.SELL, symbol="AAPL",
               quantity=Decimal("10"), price=Decimal("250")),
    ]
    tax_rep = analyze_robinhood_taxes(
        snap, txs, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    pdi_res = evaluate_portfolio_decisions(snap, constitution)

    # Backward compatibility when tax_report=None
    doc_no_tax = generate_daily_briefing(snap, pdi_res, constitution)
    assert "Robinhood 年度税务与省税行动" not in doc_no_tax.html_body

    # Year-end countdown places tax card prominently before shield/core holdings
    doc_with_tax = generate_daily_briefing(snap, pdi_res, constitution, tax_report=tax_rep)
    assert "Robinhood 年度税务与省税行动" in doc_with_tax.html_body
    assert "距年底 11 天" in doc_with_tax.html_body
    tax_idx = doc_with_tax.html_body.index("Robinhood 年度税务与省税行动")
    core_idx = doc_with_tax.html_body.index("核心大仓位简表")
    assert tax_idx < core_idx
    assert "Robinhood 年度税务与省税行动" in doc_with_tax.text_body
    assert doc_with_tax.is_no_action == doc_no_tax.is_no_action

    # Dashboard payload includes tax overview keys & tax_blocks
    payload = build_dashboard_payload(snap, pdi_res, constitution, tax_report=tax_rep)
    ov = {row[0]: row[1] for row in payload.overview[1:]}
    assert ov["tax_year"] == 2026
    assert ov["tax_days_left"] == 11
    assert ov["tax_ytd_sell_count"] == 1
    assert ov["tax_st_rate_pct"] == pytest.approx(0.46, abs=1e-6)
    assert ov["tax_lt_rate_pct"] == pytest.approx(0.33, abs=1e-6)
    assert ov["tax_data_status"] == "完整"
    assert len(payload.tax_blocks["actions"]) >= 2
    assert len(payload.tax_blocks["harvest_candidates"]) == 2
    assert len(payload.tax_blocks["symbol_summaries"]) == 2
    assert len(payload.tax_blocks["ytd_sells"]) == 2
    assert "options" in payload.tax_blocks
    assert "fifo_drifts" in payload.tax_blocks

    # CLI tax-report markdown & json with --robinhood-tx CSV override
    csv_file = tmp_path / "rh_tx.csv"
    csv_file.write_text(
        "Activity Date,Process Date,Settle Date,Instrument,Description,"
        "Trans Code,Quantity,Price,Amount\n"
        "01/10/2026,01/10/2026,01/12/2026,MSFT,Bought MSFT,Buy,10,$400.00,($4000.00)\n"
        "06/10/2026,06/10/2026,06/11/2026,MSFT,Sold MSFT,Sell,10,$460.00,$4600.00\n",
        encoding="utf-8",
    )
    code_md = cli_main(
        [
            "tax-report",
            "--source",
            "csv",
            "--robinhood-tx",
            str(csv_file),
            "--as-of",
            "2026-12-20",
            "--format",
            "markdown",
        ]
    )
    assert code_md == 0
    md_out = capsys.readouterr().out
    assert "Robinhood 2026 年度卖出汇总与省税行动报告" in md_out
    assert "MSFT" in md_out

    code_json = cli_main(
        [
            "tax-report",
            "--source",
            "csv",
            "--robinhood-tx",
            str(csv_file),
            "--as-of",
            "2026-12-20",
            "--st-rate",
            "40",
            "--format",
            "json",
        ]
    )
    assert code_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["ytd_sell_count"] == 1
    assert parsed["net_realized_gain_loss_usd"] == "600.00"
    assert parsed["short_term_tax_rate_pct"] == "40"


def test_options_fifo_pairing_and_worthless_expiration() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _mk_snapshot(as_of_day=date(2026, 12, 20))
    txs = [
        # Long call closed for profit: BTO $200 -> STC $500 => +$300
        _mk_tx(
            "opt_bto_1",
            tx_date=date(2026, 2, 1),
            tx_type=TransactionType.BUY,
            symbol="NVDA 2026-06-19 150C",
            quantity=Decimal("1"),
            price=Decimal("2.00"),
            net_amount=Decimal("-200.00"),
            description="OPT:BTO NVDA 2026-06-19 150C",
        ),
        _mk_tx(
            "opt_stc_1",
            tx_date=date(2026, 3, 1),
            tx_type=TransactionType.SELL,
            symbol="NVDA 2026-06-19 150C",
            quantity=Decimal("1"),
            price=Decimal("5.00"),
            net_amount=Decimal("500.00"),
            description="OPT:STC NVDA 2026-06-19 150C",
        ),
        # Short put closed for profit: STO $300 -> BTC $100 => +$200
        _mk_tx(
            "opt_sto_1",
            tx_date=date(2026, 4, 1),
            tx_type=TransactionType.SELL,
            symbol="AAPL 2026-05-15 200P",
            quantity=Decimal("1"),
            price=Decimal("3.00"),
            net_amount=Decimal("300.00"),
            description="OPT:STO AAPL 2026-05-15 200P",
        ),
        _mk_tx(
            "opt_btc_1",
            tx_date=date(2026, 5, 1),
            tx_type=TransactionType.BUY,
            symbol="AAPL 2026-05-15 200P",
            quantity=Decimal("1"),
            price=Decimal("1.00"),
            net_amount=Decimal("-100.00"),
            description="OPT:BTC AAPL 2026-05-15 200P",
        ),
        # Long call expired worthless before cutoff: BTO $150 => -$150
        _mk_tx(
            "opt_bto_exp",
            tx_date=date(2026, 6, 1),
            tx_type=TransactionType.BUY,
            symbol="AMD 2026-07-17 180C",
            quantity=Decimal("1"),
            price=Decimal("1.50"),
            net_amount=Decimal("-150.00"),
            description="OPT:BTO AMD 2026-07-17 180C",
        ),
    ]
    rep = analyze_robinhood_taxes(
        snap, txs, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    assert rep.option_closed_count == 2
    assert rep.option_expired_count == 1
    assert rep.option_realized_gain_loss_usd == Decimal("350.00")
    assert rep.realized_st_gain_loss_usd == Decimal("350.00")
    assert rep.net_realized_gain_loss_usd == Decimal("350.00")
    reasons = {r.underlying: r.close_reason for r in rep.option_realized_records}
    assert reasons == {"NVDA": "closed", "AAPL": "closed", "AMD": "expired"}


def test_wash_sale_partial_sell_no_self_trigger_and_conservative_disallow() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _mk_snapshot(as_of_day=date(2026, 12, 20))

    # Partial sell: buy 10 shares, sell 5 at a loss within 30 days, NO other buy -> NOT a wash sale
    txs_partial = [
        _mk_tx("bp1", tx_date=date(2026, 5, 1), tx_type=TransactionType.BUY, symbol="PART",
               quantity=Decimal("10"), price=Decimal("100")),
        _mk_tx("sp1", tx_date=date(2026, 5, 10), tx_type=TransactionType.SELL, symbol="PART",
               quantity=Decimal("5"), price=Decimal("80")),
    ]
    rep_partial = analyze_robinhood_taxes(
        snap, txs_partial, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    assert rep_partial.wash_sale_count == 0
    assert rep_partial.wash_sale_disallowed_loss_usd == Decimal("0.00")
    assert rep_partial.net_realized_gain_loss_usd == Decimal("-100.00")

    # Conservative wash-sale disallowance: +500 gain, -200 wash-sale loss -> net taxable is +500
    txs_ws = [
        _mk_tx("bg1", tx_date=date(2026, 1, 5), tx_type=TransactionType.BUY, symbol="WIN",
               quantity=Decimal("10"), price=Decimal("100")),
        _mk_tx("sg1", tx_date=date(2026, 2, 5), tx_type=TransactionType.SELL, symbol="WIN",
               quantity=Decimal("10"), price=Decimal("150")),
        _mk_tx("bl1", tx_date=date(2026, 1, 10), tx_type=TransactionType.BUY, symbol="LOSE",
               quantity=Decimal("10"), price=Decimal("100")),
        _mk_tx("sl1", tx_date=date(2026, 3, 1), tx_type=TransactionType.SELL, symbol="LOSE",
               quantity=Decimal("10"), price=Decimal("80")),
        _mk_tx("bl2", tx_date=date(2026, 3, 15), tx_type=TransactionType.BUY, symbol="LOSE",
               quantity=Decimal("10"), price=Decimal("82")),
    ]
    rep_ws = analyze_robinhood_taxes(
        snap, txs_ws, constitution, tax_year=2026, as_of_date=date(2026, 12, 20),
        short_term_tax_rate_pct=Decimal("46"),
    )
    assert rep_ws.wash_sale_count == 1
    assert rep_ws.wash_sale_disallowed_loss_usd == Decimal("200.00")
    assert rep_ws.raw_net_realized_gain_loss_usd == Decimal("300.00")
    assert rep_ws.net_realized_gain_loss_usd == Decimal("500.00")
    assert rep_ws.estimated_tax_owed_usd == Decimal("230.00")


def test_cross_rh_overlap_fifo_drift_and_paired_tax_plan() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    ts = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
    positions = [
        Position(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="OKLL",
            asset_type=AssetType.ETF,
            quantity=Decimal("10"),
            average_cost=Decimal("450"),
            market_price=Decimal("50"),
            market_value=Decimal("500"),
            as_of=ts,
            source="test",
        ),
        Position(
            account_id="robinhood_ROTH1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.ROTH_IRA,
            symbol="OKLL",
            asset_type=AssetType.ETF,
            quantity=Decimal("2"),
            average_cost=Decimal("60"),
            market_price=Decimal("50"),
            market_value=Decimal("100"),
            as_of=ts,
            source="test",
        ),
        Position(
            account_id="robinhood_TAX1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="TQQQ",
            asset_type=AssetType.ETF,
            quantity=Decimal("10"),
            average_cost=Decimal("40"),
            market_price=Decimal("100"),
            market_value=Decimal("1000"),
            as_of=ts,
            source="test",
        ),
    ]
    snap = _mk_snapshot(positions=positions, as_of_day=date(2026, 12, 20))
    txs = [
        # FIFO remaining for OKLL is 8, but snapshot says 10 => drift of -2
        _mk_tx("b_okll", account_id="robinhood_TAX1", tx_date=date(2026, 2, 1),
               tx_type=TransactionType.BUY, symbol="OKLL", quantity=Decimal("8"),
               price=Decimal("200")),
    ]
    rep = analyze_robinhood_taxes(
        snap, txs, constitution, tax_year=2026, as_of_date=date(2026, 12, 20)
    )
    okll_cand = next(c for c in rep.harvest_candidates if c.symbol == "OKLL")
    assert len(okll_cand.cross_rh_held_accounts) == 1
    assert "Roth IRA" in okll_cand.cross_rh_held_accounts[0]

    drift_by_sym = {d.symbol: d for d in rep.fifo_position_drifts}
    assert "OKLL" in drift_by_sym
    assert drift_by_sym["OKLL"].delta_qty == Decimal("-2")
    assert "TQQQ" in drift_by_sym
    assert drift_by_sym["TQQQ"].delta_qty == Decimal("-10")

    assert rep.paired_tax_plan is not None
    assert "OKLL" in rep.paired_tax_plan.loss_symbols
    assert any(s.startswith("TQQQ") for s in rep.paired_tax_plan.gain_symbols_unlocked)
    assert rep.paired_tax_plan.prohibited_gains_offset_usd == Decimal("600.00")


def test_email_compact_mode_and_auto_expand_triggers() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    # Calm day in June: >60 days left, no recent sell/option, no wash sale, complete data
    snap_june = _mk_snapshot(as_of_day=date(2026, 6, 15))
    txs_calm = [
        _mk_tx("b1", tx_date=date(2026, 1, 5), tx_type=TransactionType.BUY, symbol="AAPL",
               quantity=Decimal("10"), price=Decimal("150")),
        _mk_tx("s1", tx_date=date(2026, 2, 5), tx_type=TransactionType.SELL, symbol="AAPL",
               quantity=Decimal("10"), price=Decimal("200")),
    ]
    rep_calm = analyze_robinhood_taxes(
        snap_june, txs_calm, constitution, tax_year=2026, as_of_date=date(2026, 6, 15)
    )
    assert rep_calm.should_expand_in_email is False
    pdi_res = evaluate_portfolio_decisions(snap_june, constitution)
    doc_compact = generate_daily_briefing(snap_june, pdi_res, constitution, tax_report=rep_calm)
    assert "2026 RH 税务巡检" in doc_compact.html_body
    assert "Robinhood 年度税务与省税行动" not in doc_compact.html_body

    # Same June day, but a sell occurred 3 days ago -> auto-expand
    txs_recent = txs_calm + [
        _mk_tx("b2", tx_date=date(2026, 5, 1), tx_type=TransactionType.BUY, symbol="MSFT",
               quantity=Decimal("5"), price=Decimal("400")),
        _mk_tx("s2", tx_date=date(2026, 6, 12), tx_type=TransactionType.SELL, symbol="MSFT",
               quantity=Decimal("5"), price=Decimal("420")),
    ]
    rep_recent = analyze_robinhood_taxes(
        snap_june, txs_recent, constitution, tax_year=2026, as_of_date=date(2026, 6, 15)
    )
    assert rep_recent.should_expand_in_email is True
    doc_expanded = generate_daily_briefing(snap_june, pdi_res, constitution, tax_report=rep_recent)
    assert "Robinhood 年度税务与省税行动" in doc_expanded.html_body


def test_evaluate_tax_switch_and_cli(capsys) -> None:
    import json

    from investment_agent.tax import HoldingTerm, evaluate_tax_switch

    constitution = load_constitution(Path("config/investment_constitution.yaml"))

    # 1. CA LT 33% gain: low alpha (1.0% < 1.45% hurdle) -> HOLD_TAX_DRAG_TOO_HIGH
    res_hold = evaluate_tax_switch(
        sell_symbol="MCD",
        buy_symbol="NVDA",
        expected_annual_alpha_pct=Decimal("1.0"),
        constitution=constitution,
        quantity=Decimal("50"),
        current_price=Decimal("300"),
        avg_cost=Decimal("150"),
        holding_term=HoldingTerm.LONG_TERM,
    )
    assert res_hold.verdict == "HOLD_TAX_DRAG_TOO_HIGH"
    assert res_hold.estimated_tax_bill_usd > Decimal("0")
    assert res_hold.exact_after_tax_breakeven_alpha_pct > Decimal("1.0")

    # 2. CA LT 33% gain: high alpha -> SWITCH_WORTHWHILE
    res_go = evaluate_tax_switch(
        sell_symbol="MCD",
        buy_symbol="NVDA",
        expected_annual_alpha_pct=Decimal("12.0"),
        constitution=constitution,
        quantity=Decimal("50"),
        current_price=Decimal("300"),
        avg_cost=Decimal("150"),
        holding_term=HoldingTerm.LONG_TERM,
    )
    assert res_go.verdict == "SWITCH_WORTHWHILE"
    assert res_go.net_advantage_usd > Decimal("0")

    # 3. CA ST 46% gain inferred from tx history with approaching-LT warning
    txs_near_lt = [
        _mk_tx(
            "b_near",
            tx_date=date(2026, 1, 10),
            tx_type=TransactionType.BUY,
            symbol="AAPL",
            quantity=Decimal("10"),
            price=Decimal("150"),
        )
    ]
    res_st = evaluate_tax_switch(
        sell_symbol="AAPL",
        buy_symbol="MSFT",
        expected_annual_alpha_pct=Decimal("4.0"),
        constitution=constitution,
        transactions=txs_near_lt,
        quantity=Decimal("10"),
        current_price=Decimal("220"),
        avg_cost=Decimal("150"),
        as_of_date=date(2026, 12, 20),
    )
    assert res_st.holding_term == HoldingTerm.SHORT_TERM
    assert res_st.applicable_tax_rate_pct == constitution.tax_profile.short_term_tax_rate_pct
    assert any("临近长期优惠税率" in w for w in res_st.warnings)

    # 4. Unrealized loss -> TLH_BONUS_SWITCH with negative tax bill (credit) + wash-sale warning
    res_loss = evaluate_tax_switch(
        sell_symbol="INTC",
        buy_symbol="VOO",
        expected_annual_alpha_pct=Decimal("1.0"),
        constitution=constitution,
        quantity=Decimal("100"),
        current_price=Decimal("20"),
        avg_cost=Decimal("40"),
        holding_term=HoldingTerm.LONG_TERM,
    )
    assert res_loss.verdict == "TLH_BONUS_SWITCH"
    assert res_loss.estimated_tax_bill_usd < Decimal("0")
    assert any("洗售" in w for w in res_loss.warnings)

    # 5. CLI tax-switch-check (markdown & json)
    rc_md = cli_main(
        [
            "tax-switch-check",
            "--sell",
            "MCD",
            "--buy",
            "NVDA",
            "--alpha",
            "5",
            "--price",
            "300",
            "--avg-cost",
            "150",
            "--qty",
            "50",
            "--holding-term",
            "long_term",
        ]
    )
    assert rc_md == 0
    out_md = capsys.readouterr().out
    assert "加州 Taxable 税后换股测算" in out_md
    assert "MCD → NVDA" in out_md

    rc_json = cli_main(
        [
            "tax-switch-check",
            "--sell",
            "INTC",
            "--buy",
            "VOO",
            "--alpha",
            "1",
            "--price",
            "20",
            "--avg-cost",
            "40",
            "--qty",
            "100",
            "--holding-term",
            "long_term",
            "--format",
            "json",
        ]
    )
    assert rc_json == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["verdict"] == "TLH_BONUS_SWITCH"

