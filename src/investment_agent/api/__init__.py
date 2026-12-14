"""Phase 2 REST API package (FastAPI)."""

from investment_agent.api.app import create_app
from investment_agent.api.service import ApiSettings, InvestmentApiService

__all__ = ["ApiSettings", "InvestmentApiService", "create_app"]
