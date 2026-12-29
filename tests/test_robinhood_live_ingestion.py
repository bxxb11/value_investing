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


def test_normalize_robinhood_option_orders() -> None:
    payload = {
        "accounts": [
            {
                "account_number": "RH-9001",
                "account_name": "Robinhood Individual",
                "brokerage_account_type": "individual",
                "portfolio_cash": "1000.00",
            }
        ],
        "positions": [],
        "orders": [],
        "option_orders": [
            {
                "id": "opt-ord-1",
                "account_number": "RH-9001",
                "chain_symbol": "NVDA",
                "state": "filled",
                "quantity": "1",
                "processed_quantity": "1",
                "price": "2.50",
                "direction": "debit",
                "updated_at": "2026-06-10T15:00:00Z",
                "legs": [
                    {
                        "side": "buy",
                        "position_effect": "open",
                        "expiration_date": "2026-07-17",
                        "strike_price": "150.0000",
                        "option_type": "call",
                    }
                ],
            },
            {
                "id": "opt-ord-2",
                "account_number": "RH-9001",
                "chain_symbol": "NVDA",
                "state": "filled",
                "quantity": "1",
                "processed_quantity": "1",
                "price": "4.00",
                "direction": "credit",
                "updated_at": "2026-06-20T15:00:00Z",
                "legs": [
                    {
                        "side": "sell",
                        "position_effect": "close",
                        "expiration_date": "2026-07-17",
                        "strike_price": "150.0000",
                        "option_type": "call",
                    }
                ],
            },
        ],
    }
    _, _, _, txs = normalize_robinhood_payload(
        payload,
        as_of=datetime(2026, 12, 20, 16, 0, tzinfo=UTC),
    )
    assert len(txs) == 2
    by_id = {t.broker_tx_id: t for t in txs}
    assert by_id["opt-ord-1"].description == "OPT:BTO NVDA 2026-07-17 150C"
    assert by_id["opt-ord-1"].tx_type == TransactionType.BUY
    assert by_id["opt-ord-1"].net_amount == Decimal("-250.0000")
    assert by_id["opt-ord-2"].description == "OPT:STC NVDA 2026-07-17 150C"
    assert by_id["opt-ord-2"].tx_type == TransactionType.SELL
    assert by_id["opt-ord-2"].net_amount == Decimal("400.0000")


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


def test_fetch_robin_stocks_bundle_resolves_symbols_and_skips_truncation(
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
        load_account_profile=lambda dataType="results": [
            {
                "account_number": "IND-101",
                "brokerage_account_type": "individual",
                "portfolio_cash": "1000.00",
                "url": "https://api.robinhood.com/accounts/IND-101/",
            },
            {
                "account_number": "IND-202",
                "brokerage_account_type": "individual",
                "portfolio_cash": "2000.00",
                "url": "https://api.robinhood.com/accounts/IND-202/",
            },
        ],
        load_portfolio_profile=lambda: {"equity": "10000.00"},
    )

    def fake_orders(account_number=None):
        if account_number == "IND-101":
            rows = [
                {
                    "id": f"ord-101-{i}",
                    "account": "https://api.robinhood.com/accounts/IND-101/",
                    "instrument": "https://api.robinhood.com/instruments/aapl/",
                    "side": "buy",
                    "state": "filled",
                    "cumulative_quantity": "1",
                    "average_price": "200.00",
                    "last_transaction_at": "2026-05-01T15:00:00Z",
                }
                for i in range(420)
            ]
            rows.append(
                {
                    "id": "ord-cancelled",
                    "account": "https://api.robinhood.com/accounts/IND-101/",
                    "instrument": "https://api.robinhood.com/instruments/bad/",
                    "state": "cancelled",
                }
            )
            return rows
        return [
            {
                "id": "ord-202-sell",
                "account": "https://api.robinhood.com/accounts/IND-202/",
                "instrument": "https://api.robinhood.com/instruments/msft/",
                "side": "sell",
                "state": "filled",
                "cumulative_quantity": "2",
                "average_price": "450.00",
                "executions": [
                    {
                        "timestamp": "2026-06-15T18:00:00Z",
                        "settlement_date": "2026-06-16",
                    }
                ],
            }
        ]

    resolved_urls: list[str] = []

    def fake_get_inst(url: str):
        resolved_urls.append(url)
        if "aapl" in url:
            return {"symbol": "AAPL"}
        if "msft" in url:
            return {"symbol": "MSFT"}
        if "bad" in url:
            raise RuntimeError("Should not resolve cancelled order")
        return {}

    fake_rh = types.SimpleNamespace(
        login=lambda **kwargs: {},
        profiles=fake_profiles,
        account=types.SimpleNamespace(
            get_open_stock_positions=lambda account_number=None: [],
            build_holdings=lambda: {},
            get_dividends=lambda: [
                {
                    "id": "div-1",
                    "account": "https://api.robinhood.com/accounts/IND-202/",
                    "instrument": "https://api.robinhood.com/instruments/msft/",
                    "amount": "12.50",
                    "paid_at": "2026-07-01T00:00:00Z",
                    "state": "paid",
                },
                {
                    "id": "div-void",
                    "account": "https://api.robinhood.com/accounts/IND-202/",
                    "instrument": "https://api.robinhood.com/instruments/bad/",
                    "amount": "5.00",
                    "state": "voided",
                },
            ],
        ),
        stocks=types.SimpleNamespace(
            get_instrument_by_url=fake_get_inst,
            get_latest_price=lambda sym: ["200.00"],
        ),
        orders=types.SimpleNamespace(get_all_stock_orders=fake_orders),
    )
    fake_pkg = types.SimpleNamespace(robinhood=fake_rh)
    monkeypatch.setitem(__import__("sys").modules, "robin_stocks", fake_pkg)
    monkeypatch.setitem(__import__("sys").modules, "robin_stocks.robinhood", fake_rh)

    bundle = fetch_robin_stocks_bundle()
    assert len(bundle["orders"]) == 421  # No 400 truncation, cancelled skipped
    assert len(bundle["dividends"]) == 1  # Voided skipped
    assert bundle["dividends"][0]["symbol"] == "MSFT"
    assert bundle["dividends"][0]["account_number"] == "IND-202"
    assert all("bad" not in u for u in resolved_urls)
    # Instrument URL cache prevents redundant lookups across 420 AAPL orders
    assert resolved_urls.count("https://api.robinhood.com/instruments/aapl/") == 1

    _, _, _, txs = normalize_robinhood_payload(bundle, source="robin_stocks:readonly")
    msft_sell = next(t for t in txs if t.broker_tx_id == "ord-202-sell")
    assert msft_sell.symbol == "MSFT"
    assert msft_sell.account_id == "robinhood_IND-202"
    assert msft_sell.tx_date == date(2026, 6, 15)
    assert msft_sell.settle_date == date(2026, 6, 16)
    assert msft_sell.net_amount == Decimal("900.0000")


def test_supabase_repo_delete_null_symbol_and_paginated_list() -> None:
    from investment_agent.models.domain import Broker, Transaction

    seen_requests: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, request.url.path, dict(request.url.params)))
        if request.method == "DELETE" and request.url.path.endswith("/transactions"):
            return httpx.Response(200, json=[{"id": 1}])
        if request.method == "GET" and request.url.path.endswith("/transactions"):
            offset = int(request.url.params.get("offset", "0"))
            if offset == 0:
                return httpx.Response(
                    200,
                    json=[
                        {
                            "fingerprint": f"fp-{i}",
                            "account_id": "robinhood_TAX1",
                            "broker": "robinhood",
                            "broker_tx_id": f"tx-{i}",
                            "tx_date": "2026-06-01",
                            "symbol": "AAPL",
                            "tx_type": "buy",
                            "quantity": "1",
                            "price": "100",
                            "fees": "0",
                            "net_amount": "-100",
                            "source": "test",
                        }
                        for i in range(1000)
                    ],
                )
            return httpx.Response(
                200,
                json=[
                    {
                        "fingerprint": "fp-last",
                        "account_id": "robinhood_TAX1",
                        "broker": "robinhood",
                        "broker_tx_id": "tx-last",
                        "tx_date": "2025-01-01",
                        "symbol": "MSFT",
                        "tx_type": "sell",
                        "quantity": "1",
                        "price": "400",
                        "fees": "0",
                        "net_amount": "400",
                        "source": "test",
                    }
                ],
            )
        return httpx.Response(201, json=[])

    repo = SupabasePortfolioRepository(
        SupabaseConfig(url="https://example.supabase.co", service_role_key="test-key"),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    # Empty/null-symbol input should issue zero DELETE requests
    no_sym_tx = Transaction(
        fingerprint="fp-null",
        account_id="robinhood_TAX1",
        broker=Broker.ROBINHOOD,
        broker_tx_id="tx-null",
        tx_date=date(2026, 1, 1),
        symbol=None,
        tx_type=TransactionType.BUY,
        net_amount=Decimal("-100"),
        source="test",
    )
    assert repo.delete_null_symbol_transactions([no_sym_tx]) == 0
    assert seen_requests == []

    # Resolved symbol triggers DELETE with symbol=is.null
    good_tx = no_sym_tx.model_copy(update={"symbol": "AAPL", "broker_tx_id": "tx-good"})
    deleted = repo.delete_null_symbol_transactions([good_tx])
    assert deleted == 1
    assert seen_requests[0][0] == "DELETE"
    assert seen_requests[0][2]["symbol"] == "is.null"
    assert seen_requests[0][2]["broker"] == "eq.robinhood"
    assert seen_requests[0][2]["account_id"] == "eq.robinhood_TAX1"
    assert '"tx-good"' in seen_requests[0][2]["broker_tx_id"]

    # Paginated list_all_transactions traverses multiple pages
    all_txs = repo.list_all_transactions(broker="robinhood")
    assert len(all_txs) == 1001
    assert all_txs[-1].symbol == "MSFT"


