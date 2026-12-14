"""FastAPI application factory for the Personal Investment Agent Phase 2 REST API."""

from __future__ import annotations

import hmac
from decimal import Decimal
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware

from investment_agent.api.schemas import (
    DataSourceMode,
    DecisionCreateRequest,
    DecisionCreateResponse,
    DecisionListResponse,
    DecisionSourceMode,
    HealthResponse,
    MacroStrategyResponse,
    PDIResponse,
    PortfolioOverviewResponse,
    PreTradeChallengeRequest,
    RobinhoodSyncRequest,
    RobinhoodSyncResponse,
)
from investment_agent.api.service import ApiSettings, InvestmentApiService
from investment_agent.decisions.challenge import PreTradeChallenge
from investment_agent.ingestion.robin_stocks_client import RobinhoodInteractiveLoginRequiredError


def create_app(
    *,
    settings: ApiSettings | None = None,
    service: InvestmentApiService | None = None,
) -> FastAPI:
    """Create a stateless FastAPI application exposing Phase 2 deterministic engines."""
    resolved_settings = settings or (service.settings if service is not None else ApiSettings())
    api_service = service or InvestmentApiService(resolved_settings)

    app = FastAPI(
        title="Personal Investment Agent API",
        version="0.1.0",
        description=(
            "Stateless, RECOMMEND_ONLY REST API exposing deterministic portfolio reconciliation, "
            "P0 Data Quality Gate, Macro Tri-Factor SGOV Shield, monthly DCA routing, "
            "P0-P4 PDI recommendations, Pre-Trade Challenge, and Decision Journal."
        ),
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:8501",
            "http://127.0.0.1:8501",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )

    def _verify_auth(
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    ) -> None:
        expected = resolved_settings.auth_token
        if not expected:
            return
        candidate = x_api_key
        if candidate is None and authorization and authorization.lower().startswith("bearer "):
            candidate = authorization[7:].strip()
        if not candidate or not hmac.compare_digest(candidate, expected):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing API authentication token.",
            )

    auth_dep = [Depends(_verify_auth)]

    @app.get("/api/v1/health", response_model=HealthResponse, tags=["System"])
    def health() -> HealthResponse:
        return api_service.get_health()

    @app.get(
        "/api/v1/portfolio/overview",
        response_model=PortfolioOverviewResponse,
        dependencies=auth_dep,
        tags=["Portfolio"],
    )
    def portfolio_overview(
        source: Annotated[DataSourceMode, Query()] = "auto",
        offline: Annotated[bool, Query()] = False,
    ) -> PortfolioOverviewResponse:
        try:
            return api_service.get_portfolio_overview(source=source, offline=offline)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    @app.get(
        "/api/v1/strategy/macro-dca",
        response_model=MacroStrategyResponse,
        dependencies=auth_dep,
        tags=["Strategy"],
    )
    def strategy_macro_dca(
        source: Annotated[DataSourceMode, Query()] = "auto",
        offline: Annotated[bool, Query()] = False,
        amount: Annotated[Decimal | None, Query(gt=0)] = None,
        cape: Annotated[Decimal | None, Query(gt=0)] = None,
    ) -> MacroStrategyResponse:
        try:
            return api_service.get_macro_and_dca(
                source=source,
                offline=offline,
                amount_usd=amount,
                cape_override=cape,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    @app.get(
        "/api/v1/pdi/recommendations",
        response_model=PDIResponse,
        dependencies=auth_dep,
        tags=["PDI"],
    )
    def pdi_recommendations(
        source: Annotated[DataSourceMode, Query()] = "auto",
        offline: Annotated[bool, Query()] = False,
    ) -> PDIResponse:
        try:
            return api_service.get_pdi_recommendations(source=source, offline=offline)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    @app.post(
        "/api/v1/pdi/pre-trade-challenge",
        response_model=PreTradeChallenge,
        dependencies=auth_dep,
        tags=["PDI"],
    )
    def pre_trade_challenge(request: PreTradeChallengeRequest) -> PreTradeChallenge:
        try:
            return api_service.build_pre_trade_challenge(request)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    @app.get(
        "/api/v1/decisions",
        response_model=DecisionListResponse,
        dependencies=auth_dep,
        tags=["Decisions"],
    )
    def list_decisions(
        source: Annotated[DecisionSourceMode, Query()] = "auto",
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> DecisionListResponse:
        try:
            return api_service.list_decisions(source=source, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    @app.post(
        "/api/v1/decisions",
        response_model=DecisionCreateResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=auth_dep,
        tags=["Decisions"],
    )
    def create_decision(request: DecisionCreateRequest) -> DecisionCreateResponse:
        try:
            return api_service.create_decision(request)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc

    @app.post(
        "/api/v1/sync/robinhood",
        response_model=RobinhoodSyncResponse,
        dependencies=auth_dep,
        tags=["Sync"],
    )
    def sync_robinhood(
        request: RobinhoodSyncRequest | None = None,
    ) -> RobinhoodSyncResponse:
        payload = request or RobinhoodSyncRequest()
        try:
            return api_service.sync_robinhood(payload)
        except (ValueError, RobinhoodInteractiveLoginRequiredError) as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return app
