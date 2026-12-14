"""Thin HTTP client used by the Streamlit Dashboard to call the FastAPI REST API."""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

import httpx


class ApiClientError(RuntimeError):
    """Raised when the FastAPI backend returns an error or is unreachable."""


class InvestmentApiClient:
    """Stateless HTTP client targeting the Phase 2 FastAPI service."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        auth_token: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        resolved_url = base_url or os.environ.get("INVEST_AGENT_API_URL", "http://127.0.0.1:8000")
        self.base_url = resolved_url.rstrip("/")
        self.auth_token = auth_token or os.environ.get("API_AUTH_TOKEN") or None
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.auth_token:
            headers["X-API-Key"] = self.auth_token
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.request(
                    method,
                    url,
                    headers=self._headers(),
                    params=clean_params or None,
                    json=json_body,
                )
        except httpx.HTTPError as exc:
            raise ApiClientError(f"无法连接后端 API ({url}): {exc}") from exc

        if resp.status_code >= 400:
            detail = resp.text
            try:
                payload = resp.json()
                if isinstance(payload, dict) and "detail" in payload:
                    detail = str(payload["detail"])
            except ValueError:
                pass
            raise ApiClientError(f"API 请求失败 ({resp.status_code}): {detail}")

        return resp.json()

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/health")

    def portfolio_overview(self, *, source: str = "auto", offline: bool = False) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/v1/portfolio/overview",
            params={"source": source, "offline": str(offline).lower()},
        )

    def macro_dca(
        self,
        *,
        source: str = "auto",
        offline: bool = False,
        amount: Decimal | None = None,
        cape: Decimal | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/v1/strategy/macro-dca",
            params={
                "source": source,
                "offline": str(offline).lower(),
                "amount": str(amount) if amount is not None else None,
                "cape": str(cape) if cape is not None else None,
            },
        )

    def pdi_recommendations(
        self,
        *,
        source: str = "auto",
        offline: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/v1/pdi/recommendations",
            params={"source": source, "offline": str(offline).lower()},
        )

    def pre_trade_challenge(
        self,
        *,
        symbol: str,
        proposed_action: str,
        source: str = "auto",
        offline: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/pdi/pre-trade-challenge",
            json_body={
                "symbol": symbol,
                "proposed_action": proposed_action,
                "source": source,
                "offline": offline,
            },
        )

    def list_decisions(self, *, source: str = "auto", limit: int = 100) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/v1/decisions",
            params={"source": source, "limit": limit},
        )

    def create_decision(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/api/v1/decisions", json_body=payload)

    def sync_robinhood(
        self,
        *,
        live_prices: bool = True,
        save_supabase: bool | None = True,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/sync/robinhood",
            json_body={
                "live_prices": live_prices,
                "save_supabase": save_supabase,
            },
        )
