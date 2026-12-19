"""Tests for dual-backend Robinhood payload normalization and sync-robinhood CLI."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx

from investment_agent.cli import main
from investment_agent.ingestion.robinhood_live import normalize_robinhood_payload
from investment_agent.models.domain import AccountType, AssetType, TransactionType
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
from investment_agent.storage.repository import SupabaseConfig
from investment_agent.storage.supabase_repo import SupabasePortfolioRepository


def test_normalize_robinhood_for_agents_payload() -> None:
    payload = {
        "accounts": [
            {
                "account_number": "RH-9001",
                "account_name": "Robinhood Individual",
                "brokerage_account_type": "individual",
                "portfolio_cash": "6200.00",
            }
        ],
        "positions": [
            {
                "account_number": "RH-9001",
                "symbol": "VOO",
                "asset_type": "etf",
                "quantity": "120",
                "average_buy_price": "450.00",
                "last_trade_price": "530.00",
            },
            {
                "account_number": "RH-9001",
                "symbol": "MSFT",
                "asset_type": "stock",
                "quantity": "50",
                "average_buy_price": "380.00",
                "last_trade_price": "420.00",
            },
            {
                "account_number": "RH-9001",
                "symbol": "CLOSED_TICKER",
                "quantity": "0",
                "price": "10.00",
            },
        ],
        "orders": [
            {
                "id": "ord-1",
                "account": "https://api.robinhood.com/accounts/RH-9001/",
                "symbol": "MSFT",
                "side": "buy",
                "state": "filled",
                "cumulative_quantity": "10",
                "average_price": "410.00",
                "executed_at": "2026-11-20T15:30:00Z",
            },
            {
                "id": "ord-2",
                "account_number": "RH-9001",
                "symbol": "AAPL",
                "side": "buy",
                "state": "cancelled",
                "quantity": "5",
                "price": "200.00",
                "executed_at": "2026-11-21T15:30:00Z",
            },
        ],
        "dividends": [
            {
                "id": "div-1",
                "account_number": "RH-9001",
                "symbol": "VOO",
                "amount": "185.40",
                "paid_at": "2026-11-15T00:00:00Z",
                "state": "paid",
            }
        ],
    }

    accounts, positions, cash_balances, txs = normalize_robinhood_payload(
        payload,
        as_of=datetime(2026, 11, 27, 16, 0, tzinfo=UTC),
        account_types={"robinhood_taxable": AccountType.TAXABLE},
    )

    assert len(accounts) == 1
    assert accounts[0].account_id == "robinhood_RH-9001"
    assert accounts[0].account_type == AccountType.TAXABLE
    assert len(positions) == 2
    by_sym = {p.symbol: p for p in positions}
    assert by_sym["VOO"].asset_type == AssetType.ETF
    assert by_sym["VOO"].market_value == Decimal("63600.0000")
    assert by_sym["MSFT"].asset_type == AssetType.EQUITY
    assert by_sym["MSFT"].unrealized_pnl == Decimal("2000.0000")

    assert len(cash_balances) == 1
    assert cash_balances[0].amount == Decimal("6200.0000")

    # Cancelled order must be excluded; filled buy + paid dividend remain
    assert len(txs) == 2
    tx_by_type = {t.tx_type: t for t in txs}
    assert tx_by_type[TransactionType.BUY].net_amount == Decimal("-4100.0000")
    assert tx_by_type[TransactionType.DIVIDEND].net_amount == Decimal("185.4000")


def test_normalize_robin_stocks_dict_payload() -> None:
    payload = {
        "account": {"account_number": "123456", "cash": "5500.00"},
        "holdings": {
            "VOO": {
                "price": "530.00",
                "quantity": "100",
                "average_buy_price": "450.00",
                "equity": "53000.00",
                "type": "etf",
            },
            "GOOGL": {
                "price": "180.00",
                "quantity": "50",
                "average_buy_price": "150.00",
                "equity": "9000.00",
                "type": "stock",
            },
        },
    }

    accounts, positions, cash_balances, txs = normalize_robinhood_payload(
        payload,
        as_of=datetime(2026, 11, 27, 16, 0, tzinfo=UTC),
    )
    snap = build_portfolio_snapshot(
        accounts=accounts,
        positions=positions,
        cash_balances=cash_balances,
        transactions=txs,
        reference_date=date(2026, 11, 27),
    )
    assert snap.dq_report.passed is True
    assert snap.reconciliation.passed is True
    assert snap.net_liquidation_value == Decimal("67500.0000")


def test_cli_sync_robinhood_payload_json_and_mock_supabase(
    tmp_path: Path,
    monkeypatch,
) -> None:
    payload_file = tmp_path / "rh_payload.json"
    payload_file.write_text(
        json.dumps(
            {
                "accounts": [
                    {
                        "account_number": "RH-110K",
                        "account_name": "Robinhood Taxable",
                        "brokerage_account_type": "individual",
                        "cash": "6200.00",
                    }
                ],
                "positions": [
                    {
                        "account_number": "RH-110K",
                        "symbol": "VOO",
                        "asset_type": "etf",
                        "quantity": "120",
                        "average_buy_price": "450.00",
                        "price": "530.00",
                    },
                    {
                        "account_number": "RH-110K",
                        "symbol": "MSFT",
                        "asset_type": "stock",
                        "quantity": "50",
                        "average_buy_price": "380.00",
                        "price": "420.00",
                    },
                    {
                        "account_number": "RH-110K",
                        "symbol": "AAPL",
                        "asset_type": "stock",
                        "quantity": "40",
                        "average_buy_price": "195.00",
                        "price": "230.00",
                    },
                    {
                        "account_number": "RH-110K",
                        "symbol": "BRK.B",
                        "asset_type": "stock",
                        "quantity": "20",
                        "average_buy_price": "410.00",
                        "price": "460.00",
                    },
                    {
                        "account_number": "RH-110K",
                        "symbol": "NVDA",
                        "asset_type": "stock",
                        "quantity": "30",
                        "average_buy_price": "110.00",
                        "price": "140.00",
                    },
                ],
                "orders": [],
            }
        ),
        encoding="utf-8",
    )

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/portfolio_snapshots") and request.method == "POST":
            return httpx.Response(201, json=[{"id": 99}])
        return httpx.Response(201, json=[])

    mock_repo = SupabasePortfolioRepository(
        SupabaseConfig(url="https://example.supabase.co", service_role_key="test-key"),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr("investment_agent.cli._build_supabase_repo", lambda: mock_repo)

    buf = StringIO()
    with patch("sys.stdout", buf):
        exit_code = main(
            [
                "sync-robinhood",
                "--payload-json",
                str(payload_file),
                "--save-supabase",
                "--as-of",
                "2026-11-27",
            ]
        )

    assert exit_code == 0
    out = json.loads(buf.getvalue())
    assert out["net_liquidation_value"] == "113400.0000"
    assert out["dq_passed"] is True
    assert out["saved_to_supabase"] is True
    assert out["snapshot_id"] == 99
    assert ("POST", "/rest/v1/portfolio_snapshots") in calls
    assert ("POST", "/rest/v1/positions") in calls
    assert ("POST", "/rest/v1/cash_balances") in calls


def test_cli_sync_robinhood_robin_stocks_backend(monkeypatch) -> None:
    sample_bundle = {
        "accounts": [
            {
                "account_number": "RH-RS1",
                "brokerage_account_type": "individual",
                "cash": "6200.00",
            }
        ],
        "holdings": {
            "VOO": {
                "price": "530.00",
                "quantity": "100",
                "average_buy_price": "450.00",
                "equity": "53000.00",
                "type": "etf",
            }
        },
        "portfolio": {"cash": "6200.00"},
        "orders": [],
        "dividends": [],
    }
    monkeypatch.setattr(
        "investment_agent.cli.fetch_robin_stocks_bundle",
        lambda: sample_bundle,
    )
    monkeypatch.setattr("investment_agent.cli._build_supabase_repo", lambda: None)

    buf = StringIO()
    with patch("sys.stdout", buf):
        exit_code = main(
            [
                "sync-robinhood",
                "--backend",
                "robin-stocks",
                "--no-save-supabase",
                "--as-of",
                "2026-11-27",
            ]
        )

    assert exit_code == 0
    out = json.loads(buf.getvalue())
    assert out["source"] == "robin_stocks:readonly"
    assert out["net_liquidation_value"] == "59200.0000"
    assert out["dq_passed"] is True


def test_fetch_robin_stocks_bundle_multi_account_includes_roth_ira(
    monkeypatch, tmp_path
) -> None:
    import types

    from investment_agent.ingestion.robin_stocks_client import fetch_robin_stocks_bundle

    pickle_path = tmp_path / "robinhood.pickle"
    pickle_path.write_bytes(b"cached")
    monkeypatch.setattr(
        "investment_agent.ingestion.robin_stocks_client._default_pickle_path",
        lambda _name="robinhood": pickle_path,
    )

    fake_profiles = types.SimpleNamespace(
        load_account_profile=lambda dataType="indexzero": [
            {
                "account_number": "IND-101",
                "brokerage_account_type": "individual",
                "portfolio_cash": "5000.00",
                "url": "https://api.robinhood.com/accounts/IND-101/",
            },
            {
                "account_number": "ROTH-202",
                "brokerage_account_type": "ira_roth",
                "portfolio_cash": "1500.00",
                "url": "https://api.robinhood.com/accounts/ROTH-202/",
            },
        ],
        load_portfolio_profile=lambda: {"equity": "30000.00"},
    )

    def fake_open_positions(account_number=None):
        if account_number == "IND-101":
            return [
                {
                    "instrument": "https://api.robinhood.com/instruments/voo/",
                    "account_number": "IND-101",
                    "quantity": "10",
                    "average_buy_price": "500.00",
                }
            ]
        if account_number == "ROTH-202":
            return [
                {
                    "instrument": "https://api.robinhood.com/instruments/qqqm/",
                    "account_number": "ROTH-202",
                    "quantity": "20",
                    "average_buy_price": "220.00",
                }
            ]
        return []

    fake_account = types.SimpleNamespace(
        get_open_stock_positions=fake_open_positions,
        build_holdings=lambda: {},
        get_dividends=lambda: [],
    )
    fake_stocks = types.SimpleNamespace(
        get_instrument_by_url=lambda url: (
            {"symbol": "VOO", "type": "etf"}
            if "voo" in url
            else {"symbol": "QQQM", "type": "etf"}
        ),
        get_latest_price=lambda sym: ["600.00"] if sym == "VOO" else ["250.00"],
    )
    fake_orders = types.SimpleNamespace(get_all_stock_orders=lambda account_number=None: [])
    fake_rh = types.SimpleNamespace(
        login=lambda **kwargs: {},
        profiles=fake_profiles,
        account=fake_account,
        stocks=fake_stocks,
        orders=fake_orders,
    )
    fake_pkg = types.SimpleNamespace(robinhood=fake_rh)
    monkeypatch.setitem(__import__("sys").modules, "robin_stocks", fake_pkg)
    monkeypatch.setitem(__import__("sys").modules, "robin_stocks.robinhood", fake_rh)

    bundle = fetch_robin_stocks_bundle()
    accounts, positions, cash_balances, _ = normalize_robinhood_payload(
        bundle,
        source="robin_stocks:readonly",
        account_types={"robinhood_taxable": AccountType.TAXABLE},
    )

    assert len(accounts) == 2
    by_id = {a.account_id: a for a in accounts}
    assert by_id["robinhood_IND-101"].account_type == AccountType.TAXABLE
    assert by_id["robinhood_ROTH-202"].account_type == AccountType.ROTH_IRA
    assert "Roth IRA" in by_id["robinhood_ROTH-202"].account_name

    pos_by_acct = {p.account_id: p for p in positions}
    assert pos_by_acct["robinhood_IND-101"].symbol == "VOO"
    assert pos_by_acct["robinhood_ROTH-202"].symbol == "QQQM"

    cash_by_acct = {c.account_id: c.amount for c in cash_balances}
    assert cash_by_acct["robinhood_IND-101"] == Decimal("5000.0000")
    assert cash_by_acct["robinhood_ROTH-202"] == Decimal("1500.0000")

