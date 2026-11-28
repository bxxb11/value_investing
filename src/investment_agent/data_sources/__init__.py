"""External market data and SEC EDGAR fundamentals adapters."""

from investment_agent.data_sources.market_data import (
    MarketDataProvider,
    StaticMarketDataProvider,
    YFinanceMarketDataProvider,
)
from investment_agent.data_sources.sec_edgar import (
    FundamentalSummary,
    SecEdgarClient,
    parse_company_facts,
)

__all__ = [
    "FundamentalSummary",
    "MarketDataProvider",
    "SecEdgarClient",
    "StaticMarketDataProvider",
    "YFinanceMarketDataProvider",
    "parse_company_facts",
]
