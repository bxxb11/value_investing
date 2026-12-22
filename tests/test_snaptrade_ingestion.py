"""Tests for read-only SnapTrade client, Fidelity normalization, and cross-broker Supabase merge."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from investment_agent.cli import _cmd_sync_snaptrade
from investment_agent.ingestion.snaptrade_client import (
    SnapTradeAuthError,
    SnapTradeReadOnlyClient,
    load_snaptrade_profile,
    normalize_snaptrade_bundle,
)
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    CashBucket,
    MarketPrice,
    PortfolioSnapshot,
    Position,
)
from investment_agent.portfolio.snapshot import build_portfolio_snapshot


def _sample_snaptrade_bundle() -> dict[str, Any]:
    return {
        "accounts": [
            {
                "id": "acct-fid-ind",
                "number": "Z12345678",
                "name": "Fidelity Individual",
                "institution_name": "Fidelity",
                "raw_type": "INDIVIDUAL",
                "balance": {"total": {"amount": 55000.0, "currency": "USD"}},
            },
            {
                "id": "acct-fid-roth",
                "number": "R98765432",
                "name": "Fidelity Roth IRA",
                "institution_name": "Fidelity",
                "raw_type": "ROTH_IRA",
                "balance": {"total": {"amount": 25000.0, "currency": "USD"}},
            },
        ],
        "balances_by_account": {
            "acct-fid-ind": [{"currency": {"code": "USD"}, "cash": 5000.0}],
            "acct-fid-roth": [{"currency": {"code": "USD"}, "cash": 2000.0}],
        },
        "positions_by_account": {
            "acct-fid-ind": [
                {
                    "symbol": {
                        "symbol": {
                            "symbol": "VOO",
                            "type": {"description": "ETF"},
                        }
                    },
                    "units": 100.0,
                    "price": 500.0,
                    "average_purchase_price": 450.0,
                    "open_pnl": 5000.0,
                },
                {
                    "symbol": {
                        "symbol": {
                            "symbol": "SPAXX",
                            "type": {"description": "Money Market"},
                        }
                    },
                    "units": 5000.0,
                    "price": 1.0,
                },
            ],
            "acct-fid-roth": [
                {
                    "symbol": {
                        "symbol": {
                            "symbol": "QQQM",
                            "type": {"description": "ETF"},
                        }
                    },
                    "units": 100.0,
                    "price": 230.0,
                    "average_purchase_price": 200.0,
                }
            ],
        },
    }


def test_load_snaptrade_profile_from_settings_json(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "activeProfile": "personal",
                "profiles": {
                    "personal": {
                        "authMode": "oauth",
                        "oauthAccessToken": "tok-123",
                        "oauthRefreshToken": "ref-456",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    name, profile, path = load_snaptrade_profile(settings_path=settings)
    assert name == "personal"
    assert profile["oauthAccessToken"] == "tok-123"
    assert path == settings


def test_load_snaptrade_profile_missing_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in (
        "SNAPTRADE_ACCESS_TOKEN",
        "SNAPTRADE_CLIENT_ID",
        "SNAPTRADE_CONSUMER_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(SnapTradeAuthError):
        load_snaptrade_profile(settings_path=tmp_path / "missing.json")


def test_snaptrade_client_oauth_refresh_and_readonly_get(tmp_path: Path) -> None:
    expired_at = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "activeProfile": "default",
                "profiles": {
                    "default": {
                        "authMode": "oauth",
                        "oauthAccessToken": "expired-token",
                        "oauthRefreshToken": "refresh-token-1",
                        "oauthExpiresAt": expired_at,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    seen_methods: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_methods.append((request.method, request.url.path))
        if request.url.path == "/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={"token_endpoint": "https://api.snaptrade.com/oauth/token"},
            )
        if request.url.path == "/oauth/token":
            assert request.method == "POST"
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh-access-token",
                    "refresh_token": "refresh-token-2",
                    "expires_in": 3600,
                },
            )
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer fresh-access-token"
        if request.url.path == "/api/v1/accounts":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "acct-fid",
                        "number": "Z111",
                        "name": "Fidelity Individual",
                        "institution_name": "Fidelity",
                    },
                    {
                        "id": "acct-rh",
                        "number": "RH1",
                        "name": "Robinhood",
                        "institution_name": "Robinhood",
                    },
                ],
            )
        if request.url.path == "/api/v1/accounts/acct-fid/balances":
            return httpx.Response(200, json=[{"currency": {"code": "USD"}, "cash": 1000.0}])
        if request.url.path == "/api/v1/accounts/acct-fid/positions/all":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "instrument": {
                                "kind": "etf",
                                "raw_symbol": "VOO",
                                "symbol": "VOO",
                            },
                            "units": "10.0",
                            "price": "500.0",
                            "cost_basis": "450.0",
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    st_client = SnapTradeReadOnlyClient(settings_path=settings, client=http_client)
    bundle = st_client.fetch_bundle(broker_filter="fidelity")

    assert len(bundle["accounts"]) == 1
    assert bundle["accounts"][0]["id"] == "acct-fid"
    assert len(bundle["positions_by_account"]["acct-fid"]) == 1
    # Verify refreshed token persisted back to settings.json
    saved = json.loads(settings.read_text(encoding="utf-8"))
    assert saved["profiles"]["default"]["oauthAccessToken"] == "fresh-access-token"
    assert saved["profiles"]["default"]["oauthRefreshToken"] == "refresh-token-2"
    # Verify no non-GET calls were made to /api/v1/*
    api_calls = [(m, p) for m, p in seen_methods if p.startswith("/api/v1/")]
    assert all(m == "GET" for m, _ in api_calls)


def test_normalize_snaptrade_401k_balance_fallback() -> None:
    bundle = {
        "accounts": [
            {
                "id": "acct-401k",
                "number": "*****6666",
                "name": "META PLATFORMS, INC. 401(K) PLAN",
                "institution_name": "Fidelity",
                "raw_type": "401K",
                "balance": {"total": {"amount": 85000.0, "currency": "USD"}},
            }
        ],
        "balances_by_account": {
            "acct-401k": [{"currency": {"code": "USD"}, "cash": 0.0}],
        },
        "positions_by_account": {
            "acct-401k": [],
        },
    }
    accounts, positions, cash_balances = normalize_snaptrade_bundle(
        bundle, as_of=datetime(2026, 12, 19, 16, 0, tzinfo=UTC)
    )
    assert len(accounts) == 1
    assert len(positions) == 1
    assert positions[0].symbol == "401K_PLAN"
    assert positions[0].market_value == Decimal("85000.0000")
    assert cash_balances[0].amount == Decimal("0.0000")


def test_normalize_snaptrade_bundle_fidelity_individual_and_roth_ira() -> None:
    bundle = _sample_snaptrade_bundle()
    as_of = datetime(2026, 12, 19, 16, 0, tzinfo=UTC)
    accounts, positions, cash_balances = normalize_snaptrade_bundle(bundle, as_of=as_of)

    assert len(accounts) == 2
    by_id = {a.account_id: a for a in accounts}
    assert by_id["fidelity_Z12345678"].broker == Broker.FIDELITY
    assert by_id["fidelity_Z12345678"].account_type == AccountType.TAXABLE
    assert by_id["fidelity_R98765432"].broker == Broker.FIDELITY
    assert by_id["fidelity_R98765432"].account_type == AccountType.ROTH_IRA

    # SPAXX is classified as cash, not equity position; VOO and QQQM remain positions
    pos_syms = {(p.account_id, p.symbol): p for p in positions}
    assert set(pos_syms.keys()) == {
        ("fidelity_Z12345678", "VOO"),
        ("fidelity_R98765432", "QQQM"),
    }
    assert pos_syms[("fidelity_Z12345678", "VOO")].asset_type == AssetType.ETF
    assert pos_syms[("fidelity_R98765432", "QQQM")].unrealized_pnl == Decimal("3000.0000")

    # Individual cash came from SPAXX ($5,000); Roth IRA cash came from /balances ($2,000)
    cash_by_acct = {c.account_id: c for c in cash_balances}
    assert cash_by_acct["fidelity_Z12345678"].symbol == "SPAXX"
    assert cash_by_acct["fidelity_Z12345678"].amount == Decimal("5000.0000")
    assert cash_by_acct["fidelity_R98765432"].symbol == "CASH"
    assert cash_by_acct["fidelity_R98765432"].amount == Decimal("2000.0000")


class _FakeRepoWithExistingRobinhood:
    """In-memory repo pre-populated with a Robinhood snapshot to verify cross-broker merge."""

    def __init__(self, existing: PortfolioSnapshot) -> None:
        self.existing = existing
        self.saved_accounts: list[Account] = []
        self.saved_snapshot: PortfolioSnapshot | None = None
        self.saved_prices: list[MarketPrice] = []

    def latest_snapshot(self, *, passed_only: bool = True, active_brokers: list[str] | None = None):
        return (42, self.existing)

    def upsert_accounts(self, accounts: list[Account]) -> int:
        self.saved_accounts = list(accounts)
        return len(accounts)

    def save_snapshot(self, snapshot: PortfolioSnapshot) -> int:
        self.saved_snapshot = snapshot
        return 43

    def save_market_prices(self, prices: list[MarketPrice]) -> int:
        self.saved_prices = list(prices)
        return len(prices)


def test_sync_snaptrade_preserves_existing_robinhood_in_supabase(tmp_path: Path) -> None:
    as_of = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
    rh_account = Account(
        account_id="robinhood_735768715",
        broker=Broker.ROBINHOOD,
        account_name="Robinhood Individual",
        account_type=AccountType.TAXABLE,
    )
    rh_pos = Position(
        account_id="robinhood_735768715",
        broker=Broker.ROBINHOOD,
        account_type=AccountType.TAXABLE,
        symbol="GOOGL",
        asset_type=AssetType.EQUITY,
        quantity=Decimal("100"),
        average_cost=Decimal("150"),
        market_price=Decimal("200"),
        market_value=Decimal("20000"),
        as_of=as_of,
        source="robin_stocks:readonly",
    )
    rh_cash = CashBalance(
        account_id="robinhood_735768715",
        broker=Broker.ROBINHOOD,
        bucket=CashBucket.UNCLASSIFIED_CASH,
        symbol="CASH",
        amount=Decimal("3000"),
        as_of=as_of,
        source="robin_stocks:readonly",
    )
    existing_rh = build_portfolio_snapshot(
        accounts=[rh_account],
        positions=[rh_pos],
        cash_balances=[rh_cash],
        transactions=[],
        market_prices=[
            MarketPrice(
                symbol="GOOGL",
                price_date=as_of.date(),
                close_price=Decimal("200"),
                source="robin_stocks:readonly",
            )
        ],
        as_of=as_of,
        reference_date=as_of.date(),
    )
    fake_repo = _FakeRepoWithExistingRobinhood(existing_rh)

    payload_file = tmp_path / "fidelity_bundle.json"
    payload_file.write_text(json.dumps(_sample_snaptrade_bundle()), encoding="utf-8")

    buf = StringIO()
    with patch("sys.stdout", buf):
        rc = _cmd_sync_snaptrade(
            config_path=Path("config/investment_constitution.yaml"),
            broker_filter="fidelity",
            profile_name=None,
            settings_file=None,
            payload_json=payload_file,
            save_supabase=True,
            live_prices=False,
            as_of_date=as_of.date(),
            repo=fake_repo,  # type: ignore[arg-type]
        )

    assert rc == 0
    out = json.loads(buf.getvalue())
    assert out["saved_to_supabase"] is True
    assert out["snapshot_id"] == 43
    assert out["synced_brokers"] == ["fidelity"]
    assert out["preserved_brokers"] == ["robinhood"]
    assert sorted(out["accounts"]) == [
        "fidelity_R98765432",
        "fidelity_Z12345678",
        "robinhood_735768715",
    ]
    # Total NLV = Fidelity Ind ($50k + $5k) + Fidelity Roth ($23k + $2k) + RH ($20k + $3k) = $103k
    assert out["net_liquidation_value"] == "103000.0000"
    assert fake_repo.saved_snapshot is not None
    assert len(fake_repo.saved_snapshot.accounts) == 3


def test_401k_excluded_from_decisions_and_pnl_shown_in_briefing() -> None:
    from investment_agent.briefing.generator import generate_daily_briefing
    from investment_agent.config.constitution import load_constitution
    from investment_agent.pdi.engine import evaluate_portfolio_decisions
    from investment_agent.portfolio.snapshot import (
        refresh_snapshot_with_market_prices,
        split_401k_from_snapshot,
    )

    as_of = datetime(2026, 12, 19, 16, 0, tzinfo=UTC)
    taxable_acct = Account(
        account_id="robinhood_735768715",
        broker=Broker.ROBINHOOD,
        account_name="Robinhood Individual",
        account_type=AccountType.TAXABLE,
    )
    k401_acct = Account(
        account_id="fidelity_6666",
        broker=Broker.FIDELITY,
        account_name="META PLATFORMS, INC. 401(K) PLAN",
        account_type=AccountType.TRADITIONAL_IRA,
    )
    voo_pos = Position(
        account_id="robinhood_735768715",
        broker=Broker.ROBINHOOD,
        account_type=AccountType.TAXABLE,
        symbol="VOO",
        asset_type=AssetType.ETF,
        quantity=Decimal("100"),
        average_cost=Decimal("400"),
        market_price=Decimal("500"),
        market_value=Decimal("50000"),
        unrealized_pnl=Decimal("10000"),
        as_of=as_of,
        source="robin_stocks:readonly",
    )
    k401_pos = Position(
        account_id="fidelity_6666",
        broker=Broker.FIDELITY,
        account_type=AccountType.TRADITIONAL_IRA,
        symbol="O5L8",
        asset_type=AssetType.MUTUAL_FUND,
        quantity=Decimal("500"),
        average_cost=None,
        market_price=Decimal("200"),
        market_value=Decimal("100000"),
        as_of=as_of,
        source="snaptrade:readonly:fidelity",
    )
    full_snap = build_portfolio_snapshot(
        accounts=[taxable_acct, k401_acct],
        positions=[voo_pos, k401_pos],
        cash_balances=[
            CashBalance(
                account_id="robinhood_735768715",
                broker=Broker.ROBINHOOD,
                bucket=CashBucket.UNCLASSIFIED_CASH,
                symbol="CASH",
                amount=Decimal("5000"),
                as_of=as_of,
                source="robin_stocks:readonly",
            )
        ],
        transactions=[],
        market_prices=[
            MarketPrice(
                symbol="VOO",
                price_date=as_of.date(),
                close_price=Decimal("500"),
                source="test",
            ),
            MarketPrice(
                symbol="O5L8",
                price_date=as_of.date(),
                close_price=Decimal("200"),
                source="test",
            ),
        ],
        as_of=as_of,
        reference_date=as_of.date(),
    )

    # Refreshing live prices without O5L8 (non-Yahoo 401(k) trust fund) must NOT trigger P0 block
    refreshed = refresh_snapshot_with_market_prices(
        full_snap,
        [
            MarketPrice(
                symbol="VOO",
                price_date=as_of.date(),
                close_price=Decimal("510"),
                source="yfinance",
            )
        ],
        reference_date=as_of.date(),
        as_of=as_of,
    )
    assert refreshed.dq_report.passed is True
    assert all(i.code != "MISSING_PRICE" for i in refreshed.dq_report.issues)

    decision_snap, k401_nlv = split_401k_from_snapshot(full_snap)
    assert k401_nlv == Decimal("100000.0000")
    assert decision_snap.net_liquidation_value == Decimal("55000.0000")
    assert [p.symbol for p in decision_snap.positions] == ["VOO"]

    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    pdi = evaluate_portfolio_decisions(decision_snap, constitution)
    assert all(r.symbol != "O5L8" for r in pdi.recommendations)

    briefing = generate_daily_briefing(
        full_snap,
        pdi,
        constitution,
        decision_snapshot=decision_snap,
    )
    html = briefing.html_body
    # 401(k) appears in overview & scope note, but O5L8 is excluded from detailed tables
    assert "401(k) · 仅概览" in html
    assert "概览含 401(k) $100,000.00" in html
    assert "O5L8" not in html
    # VOO P&L ($10,000.00 and +25.0%) shown in tables
    assert "+$10,000.00" in html
    assert "+25.0%" in html


def test_fetch_sync_market_prices_skips_401k_and_carries_forward_nav() -> None:
    from investment_agent.cli import _fetch_sync_market_prices

    as_of = datetime(2026, 12, 22, 16, 0, tzinfo=UTC)
    rh_acct = Account(
        account_id="robinhood_735768715",
        broker=Broker.ROBINHOOD,
        account_name="Robinhood Individual",
        account_type=AccountType.TAXABLE,
    )
    k401_acct = Account(
        account_id="fidelity_6666",
        broker=Broker.FIDELITY,
        account_name="META PLATFORMS, INC. 401(K) PLAN",
        account_type=AccountType.TRADITIONAL_IRA,
    )
    voo_pos = Position(
        account_id="robinhood_735768715",
        broker=Broker.ROBINHOOD,
        account_type=AccountType.TAXABLE,
        symbol="VOO",
        asset_type=AssetType.ETF,
        quantity=Decimal("10"),
        average_cost=Decimal("400"),
        market_price=Decimal("500"),
        market_value=Decimal("5000"),
        as_of=as_of,
        source="robin_stocks:readonly",
    )
    o5l8_pos = Position(
        account_id="fidelity_6666",
        broker=Broker.FIDELITY,
        account_type=AccountType.TRADITIONAL_IRA,
        symbol="O5L8",
        asset_type=AssetType.MUTUAL_FUND,
        quantity=Decimal("500"),
        average_cost=None,
        market_price=Decimal("155.46"),
        market_value=Decimal("77730"),
        as_of=as_of,
        source="snaptrade:readonly:fidelity",
    )

    queried_symbols: list[str] = []

    class _FakeProvider:
        def fetch_latest_prices(self, symbols: list[str]) -> list[MarketPrice]:
            queried_symbols.extend(symbols)
            return [
                MarketPrice(
                    symbol="VOO",
                    price_date=as_of.date(),
                    close_price=Decimal("510"),
                    source="yfinance",
                )
            ]

    prices = _fetch_sync_market_prices(
        accounts=[rh_acct, k401_acct],
        positions=[voo_pos, o5l8_pos],
        live_prices=True,
        ref_date=as_of.date(),
        sync_source="robin_stocks:readonly",
        market_provider=_FakeProvider(),  # type: ignore[arg-type]
    )
    assert queried_symbols == ["VOO"]
    by_sym = {mp.symbol: mp for mp in prices}
    assert by_sym["VOO"].close_price == Decimal("510")
    assert by_sym["O5L8"].close_price == Decimal("155.46")
    assert by_sym["O5L8"].source == "broker_nav_carryforward"


