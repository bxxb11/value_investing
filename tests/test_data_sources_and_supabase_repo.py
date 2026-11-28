"""Tests for SEC EDGAR companyfacts parser, market data provider, and Supabase REST repo."""

from datetime import UTC, date, datetime
from decimal import Decimal

import httpx

from investment_agent.data_sources.market_data import StaticMarketDataProvider
from investment_agent.data_sources.sec_edgar import parse_company_facts
from investment_agent.models.domain import Account, Broker, MarketPrice
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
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
