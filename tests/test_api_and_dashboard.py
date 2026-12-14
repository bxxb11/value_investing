"""Tests for the Phase 2 FastAPI REST API, repository query helpers, and Plotly charts."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from investment_agent.api import ApiSettings, InvestmentApiService, create_app
from investment_agent.cli import build_parser
from investment_agent.dashboard.charts import (
    build_dca_allocation_chart,
    build_macro_thermometer_chart,
    build_nlv_history_chart,
    build_sleeve_comparison_chart,
)
from investment_agent.storage.repository import SupabaseConfig
from investment_agent.storage.supabase_repo import SupabasePortfolioRepository


def _build_test_client(tmp_path: Path, *, auth_token: str | None = None) -> TestClient:
    settings = ApiSettings(
        config_path=Path("config/investment_constitution.yaml"),
        samples_dir=Path("data/samples"),
        journal_path=tmp_path / "decision_logs.jsonl",
        auth_token=auth_token,
    )
    service = InvestmentApiService(settings)
    app = create_app(settings=settings, service=service)
    return TestClient(app)


def test_health_endpoint(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["execution_mode"] == "RECOMMEND_ONLY"
    assert isinstance(body["active_brokers"], list)


def test_portfolio_overview_and_charts(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)
    resp = client.get("/api/v1/portfolio/overview", params={"source": "csv", "offline": "true"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["data_source"] == "csv"
    assert float(body["snapshot"]["net_liquidation_value"]) > 0
    assert body["ips_check"] is not None
    assert body["rebalance"] is not None
    assert len(body["history"]) == 1

    sleeve_fig = build_sleeve_comparison_chart(body["rebalance"])
    assert len(sleeve_fig.data) == 2

    nlv_fig = build_nlv_history_chart(body["history"] * 2)
    assert len(nlv_fig.data) == 3


def test_macro_dca_endpoint_and_charts(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)
    resp = client.get(
        "/api/v1/strategy/macro-dca",
        params={"source": "csv", "offline": "true", "amount": "3000"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["data_source"] == "csv"
    assert float(body["dca_plan"]["total_amount_usd"]) == pytest.approx(3000.0)
    assert body["shield_plan"]["execution_mode"] == "RECOMMEND_ONLY"
    assert body["rebalance"]["sleeves"]

    therm_fig = build_macro_thermometer_chart(body["shield_plan"])
    assert len(therm_fig.data) == 3

    dca_fig = build_dca_allocation_chart(body["dca_plan"])
    assert len(dca_fig.data) == 1


def test_pdi_recommendations_and_pre_trade_challenge(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)
    pdi_resp = client.get(
        "/api/v1/pdi/recommendations",
        params={"source": "csv", "offline": "true"},
    )
    assert pdi_resp.status_code == 200
    pdi_body = pdi_resp.json()
    assert pdi_body["data_source"] == "csv"
    assert "recommendations" in pdi_body["pdi_result"]

    challenge_resp = client.post(
        "/api/v1/pdi/pre-trade-challenge",
        json={
            "symbol": "VOO",
            "proposed_action": "Accumulate",
            "source": "csv",
            "offline": True,
        },
    )
    assert challenge_resp.status_code == 200
    ch = challenge_resp.json()
    assert ch["symbol"] == "VOO"
    assert len(ch["questions"]) == 5


def test_decision_journal_create_validate_and_list(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)

    # Missing required fields for executed_and_recorded -> 422
    bad_resp = client.post(
        "/api/v1/decisions",
        json={
            "symbol": "VOO",
            "decision_state": "executed_and_recorded",
            "recommended_action": "Accumulate",
        },
    )
    assert bad_resp.status_code == 422

    # Valid deferred decision -> 201
    ok_resp = client.post(
        "/api/v1/decisions",
        json={
            "symbol": "qqqm",
            "decision_state": "deferred_with_reminder",
            "recommended_action": "Accumulate",
            "reminder_condition": "Wait for 5% pullback",
            "pre_trade_challenge_notes": "Checked IPS cash floor.",
        },
    )
    assert ok_resp.status_code == 201
    created = ok_resp.json()
    assert created["entry"]["symbol"] == "QQQM"
    assert "local_jsonl" in created["persisted_to"]

    list_resp = client.get("/api/v1/decisions", params={"source": "local"})
    assert list_resp.status_code == 200
    listed = list_resp.json()
    assert listed["source"] == "local"
    assert len(listed["entries"]) == 1
    assert listed["entries"][0]["symbol"] == "QQQM"


def test_optional_api_auth_token_guard(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path, auth_token="secret-token-123")

    # Health remains open
    assert client.get("/api/v1/health").status_code == 200

    # Protected endpoints reject missing/wrong token
    assert client.get("/api/v1/decisions", params={"source": "local"}).status_code == 401
    assert (
        client.get(
            "/api/v1/decisions",
            params={"source": "local"},
            headers={"X-API-Key": "wrong"},
        ).status_code
        == 401
    )

    # Both X-API-Key and Bearer token succeed
    assert (
        client.get(
            "/api/v1/decisions",
            params={"source": "local"},
            headers={"X-API-Key": "secret-token-123"},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/v1/decisions",
            params={"source": "local"},
            headers={"Authorization": "Bearer secret-token-123"},
        ).status_code
        == 200
    )


def test_supabase_repo_history_and_decision_list_helpers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/portfolio_snapshots"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 2,
                        "as_of": "2026-11-28T16:00:00+00:00",
                        "net_liquidation_value": "112000.00",
                        "invested_value": "100000.00",
                        "total_cash": "12000.00",
                        "net_external_contributions": "105000.00",
                        "reconciliation_passed": True,
                        "dq_status": "passed",
                    },
                    {
                        "id": 1,
                        "as_of": "2026-11-27T16:00:00+00:00",
                        "net_liquidation_value": "110000.00",
                        "invested_value": "98000.00",
                        "total_cash": "12000.00",
                        "net_external_contributions": "105000.00",
                        "reconciliation_passed": True,
                        "dq_status": "passed",
                    },
                ],
            )
        if request.url.path.endswith("/decision_logs"):
            return httpx.Response(
                200,
                json=[
                    {
                        "symbol": "VOO",
                        "decision_state": "rejected_with_reason",
                        "rejection_reason": "Holding cash for macro shield",
                        "pre_trade_challenge_notes": "Calm review",
                        "created_at": "2026-11-28T17:00:00+00:00",
                    }
                ],
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    repo = SupabasePortfolioRepository(
        SupabaseConfig(url="https://example.supabase.co", service_role_key="sb_secret_test"),
        client=mock_client,
    )

    history = repo.list_snapshot_history(limit=10)
    assert len(history) == 2
    # Oldest-first ordering for charting
    assert history[0]["id"] == 1
    assert history[1]["id"] == 2

    logs = repo.list_decision_logs(limit=10)
    assert len(logs) == 1
    assert logs[0].symbol == "VOO"
    assert logs[0].rejection_reason == "Holding cash for macro shield"


def test_cli_serve_and_dashboard_parser() -> None:
    parser = build_parser()
    serve_args = parser.parse_args(["serve", "--port", "8088"])
    assert serve_args.command == "serve"
    assert serve_args.host == "127.0.0.1"
    assert serve_args.port == 8088

    dash_args = parser.parse_args(["dashboard", "--port", "8502", "--api-port", "8001"])
    assert dash_args.command == "dashboard"
    assert dash_args.port == 8502
    assert dash_args.api_port == 8001


def test_supabase_config_normalizes_bare_project_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "abcdefghijklmnop")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sb_secret_test")
    cfg = SupabaseConfig.from_env()
    assert cfg.url == "https://abcdefghijklmnop.supabase.co"
    assert cfg.is_configured is True


def test_sync_robinhood_endpoint_success_and_login_required(tmp_path: Path) -> None:
    from investment_agent.ingestion.robin_stocks_client import (
        RobinhoodInteractiveLoginRequiredError,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/portfolio_snapshots") and request.method == "POST":
            return httpx.Response(201, json=[{"id": 42}])
        return httpx.Response(201, json=[])

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    repo = SupabasePortfolioRepository(
        SupabaseConfig(url="https://example.supabase.co", service_role_key="sb_secret_test"),
        client=mock_client,
    )

    def fake_fetcher() -> dict:
        return {
            "accounts": [
                {
                    "account_number": "RH-999",
                    "cash": "5000.00",
                    "type": "individual",
                }
            ],
            "holdings": {
                "VOO": {
                    "quantity": "10",
                    "average_buy_price": "500.00",
                    "price": "550.00",
                    "type": "etf",
                }
            },
            "portfolio": {"equity": "10500.00"},
            "orders": [],
            "dividends": [],
        }

    settings = ApiSettings(
        config_path=Path("config/investment_constitution.yaml"),
        samples_dir=Path("data/samples"),
        journal_path=tmp_path / "decision_logs.jsonl",
    )
    service = InvestmentApiService(settings, repo=repo, robinhood_fetcher=fake_fetcher)
    client = TestClient(create_app(settings=settings, service=service))

    resp = client.post(
        "/api/v1/sync/robinhood",
        json={"live_prices": False, "save_supabase": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["saved_to_supabase"] is True
    assert body["snapshot_id"] == 42
    assert float(body["net_liquidation_value"]) == pytest.approx(10500.0)
    assert float(body["total_cash"]) == pytest.approx(5000.0)
    assert body["positions_count"] == 1

    # Missing cached Robinhood session returns HTTP 400 with actionable guidance
    def missing_session_fetcher() -> dict:
        raise RobinhoodInteractiveLoginRequiredError("Run robinhood-login first.")

    err_service = InvestmentApiService(
        settings, repo=repo, robinhood_fetcher=missing_session_fetcher
    )
    err_client = TestClient(create_app(settings=settings, service=err_service))
    err_resp = err_client.post("/api/v1/sync/robinhood", json={"live_prices": False})
    assert err_resp.status_code == 400
    assert "robinhood-login" in err_resp.json()["detail"]

