"""Tests for SEC EDGAR companyfacts parser, market data provider, and Supabase REST repo."""

from datetime import UTC, date, datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx

from investment_agent.cli import _cmd_daily_briefing
from investment_agent.data_sources.market_data import StaticMarketDataProvider
from investment_agent.data_sources.sec_edgar import parse_company_facts
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    CashBucket,
    MarketPrice,
    Position,
)
from investment_agent.portfolio.snapshot import (
    build_portfolio_snapshot,
    refresh_snapshot_with_market_prices,
)
from investment_agent.storage.repository import SupabaseConfig
from investment_agent.storage.supabase_repo import SupabasePortfolioRepository


def test_parse_sec_edgar_company_facts() -> None:
    payload = {
        "facts": {
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "units": {
                        "shares": [
                            {
                                "form": "10-Q",
                                "end": "2026-09-30",
                                "filed": "2026-10-30",
                                "val": 7430000000,
                            }
                        ]
                    }
                }
            },
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            {
                                "form": "10-Q",
                                "end": "2026-09-30",
                                "filed": "2026-10-30",
                                "val": 65585000000,
                            }
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {
                                "form": "10-Q",
                                "end": "2026-09-30",
                                "filed": "2026-10-30",
                                "val": 24667000000,
                            }
                        ]
                    }
                },
                "NetCashProvidedByUsedInOperatingActivities": {
                    "units": {
                        "USD": [
                            {
                                "form": "10-Q",
                                "end": "2026-09-30",
                                "filed": "2026-10-30",
                                "val": 34180000000,
                            }
                        ]
                    }
                },
                "PaymentsToAcquirePropertyPlantAndEquipment": {
                    "units": {
                        "USD": [
                            {
                                "form": "10-Q",
                                "end": "2026-09-30",
                                "filed": "2026-10-30",
                                "val": 14923000000,
                            }
                        ]
                    }
                },
            },
        }
    }
    summary = parse_company_facts(
        "MSFT",
        payload,
        cik="0000789019",
        reference_date=date(2026, 11, 27),
    )
    assert summary.symbol == "MSFT"
    assert summary.revenue == Decimal("65585000000")
    assert summary.free_cash_flow == Decimal("19257000000")
    assert summary.shares_outstanding == Decimal("7430000000")
    assert summary.stale is False


def test_static_market_data_provider() -> None:
    provider = StaticMarketDataProvider(
        prices=[
            MarketPrice(symbol="VOO", price_date=date(2026, 11, 27), close_price=Decimal("530"))
        ],
        sectors={"VOO": "Broad Index / ETF"},
    )
    assert len(provider.fetch_latest_prices(["voo"])) == 1
    assert provider.fetch_sectors(["VOO"]) == {"VOO": "Broad Index / ETF"}


def test_supabase_repository_mock_transport() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/portfolio_snapshots"):
            return httpx.Response(201, json=[{"id": 42}])
        return httpx.Response(201, json=[])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    repo = SupabasePortfolioRepository(
        SupabaseConfig(url="https://example.supabase.co", service_role_key="test-key"),
        client=client,
    )
    snap = build_portfolio_snapshot(
        accounts=[Account(account_id="robinhood_RH-1", broker=Broker.ROBINHOOD)],
        positions=[],
        cash_balances=[],
        as_of=datetime(2026, 11, 27, 16, 0, tzinfo=UTC),
    )
    snapshot_id = repo.save_snapshot(snap)
    assert snapshot_id == 42
    assert ("POST", "/rest/v1/accounts") in calls
    assert ("POST", "/rest/v1/portfolio_snapshots") in calls
    assert ("POST", "/rest/v1/data_quality_logs") in calls


def test_supabase_latest_snapshot_and_live_price_daily_briefing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/portfolio_snapshots"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 77,
                        "as_of": "2026-11-25T16:00:00Z",
                        "net_liquidation_value": "59200.0000",
                        "invested_value": "53000.0000",
                        "total_cash": "6200.0000",
                        "net_external_contributions": "50000.0000",
                        "reconciliation_passed": True,
                        "dq_status": "passed",
                        "broker_basis_dates": {"robinhood": "2026-11-25"},
                    }
                ],
            )
        if request.method == "GET" and path.endswith("/accounts"):
            return httpx.Response(
                200,
                json=[
                    {
                        "account_id": "robinhood_RH-1",
                        "broker": "robinhood",
                        "account_name": "Robinhood Individual",
                        "account_type": "taxable",
                        "currency": "USD",
                        "is_active": True,
                    }
                ],
            )
        if request.method == "GET" and path.endswith("/positions"):
            return httpx.Response(
                200,
                json=[
                    {
                        "account_id": "robinhood_RH-1",
                        "broker": "robinhood",
                        "account_type": "taxable",
                        "symbol": "VOO",
                        "asset_type": "etf",
                        "quantity": "100",
                        "average_cost": "450.00",
                        "market_price": "530.00",
                        "market_value": "53000.0000",
                        "unrealized_pnl": "8000.0000",
                        "currency": "USD",
                        "as_of": "2026-11-25T16:00:00Z",
                        "source": "mcp:robinhood-for-agents:standard",
                    }
                ],
            )
        if request.method == "GET" and path.endswith("/cash_balances"):
            return httpx.Response(
                200,
                json=[
                    {
                        "account_id": "robinhood_RH-1",
                        "broker": "robinhood",
                        "bucket": "unclassified_cash",
                        "symbol": "CASH",
                        "amount": "6200.0000",
                        "currency": "USD",
                        "as_of": "2026-11-25T16:00:00Z",
                        "source": "mcp:robinhood-for-agents:standard",
                    }
                ],
            )
        if request.method == "GET" and path.endswith("/data_quality_logs"):
            return httpx.Response(200, json=[])
        return httpx.Response(201, json=[])

    repo = SupabasePortfolioRepository(
        SupabaseConfig(url="https://example.supabase.co", service_role_key="test-key"),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    loaded = repo.latest_snapshot(passed_only=True, active_brokers=["robinhood"])
    assert loaded is not None
    snapshot_id, base_snap = loaded
    assert snapshot_id == 77
    assert base_snap.broker_basis_dates == {"robinhood": "2026-11-25"}

    provider = StaticMarketDataProvider(
        prices=[
            MarketPrice(
                symbol="VOO",
                price_date=date(2026, 11, 27),
                close_price=Decimal("540.00"),
                source="yfinance",
            )
        ],
        sectors={"VOO": "Broad Index / ETF"},
    )

    refreshed = refresh_snapshot_with_market_prices(
        base_snap,
        provider.fetch_latest_prices(["VOO"]),
        reference_date=date(2026, 11, 27),
    )
    assert refreshed.net_liquidation_value == Decimal("60200.0000")
    assert refreshed.broker_basis_dates == {"robinhood": "2026-11-25"}
    assert refreshed.dq_report.passed is True

    buf = StringIO()
    with patch("sys.stdout", buf):
        exit_code = _cmd_daily_briefing(
            config_path=Path("config/investment_constitution.yaml"),
            samples_dir=Path("data/samples"),
            valuations_path=Path("data/samples/valuations_sample.yaml"),
            dry_run=True,
            as_of_date=date(2026, 11, 27),
            source="supabase",
            live_prices=True,
            market_provider=provider,
            repo=repo,
        )
    assert exit_code == 0
    out = httpx.Response(200, text=buf.getvalue()).json()
    assert out["data_source"] == "supabase"
    assert out["broker_basis_dates"] == {"robinhood": "2026-11-25"}
    assert out["net_liquidation_value"] == "60200.0000"
    assert out["dq_status"] == "passed"


def test_refresh_snapshot_flags_stale_price() -> None:
    snap = build_portfolio_snapshot(
        accounts=[
            Account(
                account_id="robinhood_RH-1",
                broker=Broker.ROBINHOOD,
                account_type=AccountType.TAXABLE,
            )
        ],
        positions=[
            Position(
                account_id="robinhood_RH-1",
                broker=Broker.ROBINHOOD,
                account_type=AccountType.TAXABLE,
                symbol="MSFT",
                asset_type=AssetType.EQUITY,
                quantity=Decimal("10"),
                average_cost=Decimal("380"),
                market_price=Decimal("420"),
                market_value=Decimal("4200"),
                as_of=datetime(2026, 11, 20, 16, 0, tzinfo=UTC),
                source="mcp:robinhood",
            )
        ],
        cash_balances=[
            CashBalance(
                account_id="robinhood_RH-1",
                broker=Broker.ROBINHOOD,
                bucket=CashBucket.UNCLASSIFIED_CASH,
                amount=Decimal("1000"),
                as_of=datetime(2026, 11, 20, 16, 0, tzinfo=UTC),
                source="mcp:robinhood",
            )
        ],
        reference_date=date(2026, 11, 20),
    )
    stale_refreshed = refresh_snapshot_with_market_prices(
        snap,
        [MarketPrice(symbol="MSFT", price_date=date(2026, 11, 20), close_price=Decimal("420"))],
        reference_date=date(2026, 11, 27),
    )
    assert stale_refreshed.dq_report.passed is False
    assert any(i.code == "PRICE_STALE" for i in stale_refreshed.dq_report.critical_issues)


def test_parse_sec_edgar_company_facts_detects_consecutive_negative_fcf_with_ytd() -> None:
    payload = {
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            {
                                "form": "10-Q",
                                "start": "2026-07-01",
                                "end": "2026-09-30",
                                "filed": "2026-11-01",
                                "val": 500000000,
                            }
                        ]
                    }
                },
                "NetCashProvidedByUsedInOperatingActivities": {
                    "units": {
                        "USD": [
                            {
                                "form": "10-Q",
                                "start": "2026-01-01",
                                "end": "2026-03-31",
                                "filed": "2026-05-01",
                                "val": 120,
                            },
                            {
                                "form": "10-Q",
                                "start": "2026-01-01",
                                "end": "2026-06-30",
                                "filed": "2026-08-01",
                                "val": 100,
                            },
                            {
                                "form": "10-Q",
                                "start": "2026-01-01",
                                "end": "2026-09-30",
                                "filed": "2026-11-01",
                                "val": 80,
                            },
                        ]
                    }
                },
                "PaymentsToAcquirePropertyPlantAndEquipment": {
                    "units": {
                        "USD": [
                            {
                                "form": "10-Q",
                                "start": "2026-01-01",
                                "end": "2026-03-31",
                                "filed": "2026-05-01",
                                "val": 20,
                            },
                            {
                                "form": "10-Q",
                                "start": "2026-01-01",
                                "end": "2026-06-30",
                                "filed": "2026-08-01",
                                "val": 50,
                            },
                            {
                                "form": "10-Q",
                                "start": "2026-01-01",
                                "end": "2026-09-30",
                                "filed": "2026-11-01",
                                "val": 70,
                            },
                        ]
                    }
                },
            }
        }
    }
    summary = parse_company_facts(
        "TEST",
        payload,
        cik="0000000001",
        reference_date=date(2026, 11, 27),
    )
    # Q1 FCF = 120-20 = +100; Q2 standalone FCF = -20-30 = -50; Q3 standalone FCF = -20-20 = -40
    assert summary.recent_quarterly_fcf == [Decimal("-40"), Decimal("-50"), Decimal("100")]
    assert summary.consecutive_negative_fcf_quarters == 2
    assert len(summary.hard_red_flags) == 1
    assert "2 consecutive quarters" in summary.hard_red_flags[0]


def test_yfinance_market_data_provider_skips_nan_closes() -> None:
    import pandas as pd
    import yfinance as yf

    from investment_agent.data_sources.market_data import YFinanceMarketDataProvider

    idx_partial = pd.to_datetime(["2026-12-14", "2026-12-15"])
    df_trailing_nan = pd.DataFrame({"Close": [123.45, float("nan")]}, index=idx_partial)
    df_all_nan = pd.DataFrame({"Close": [float("nan"), float("nan")]}, index=idx_partial)

    class _FakeTicker:
        def __init__(self, sym: str) -> None:
            self._sym = sym

        def history(self, period: str = "5d"):
            if self._sym == "NVDA":
                return df_trailing_nan
            return df_all_nan

    with patch.object(yf, "Ticker", side_effect=_FakeTicker):
        prices = YFinanceMarketDataProvider().fetch_latest_prices(["NVDA", "BADSYM"])

    assert len(prices) == 1
    assert prices[0].symbol == "NVDA"
    assert prices[0].price_date == date(2026, 12, 14)
    assert prices[0].close_price == Decimal("123.45")

