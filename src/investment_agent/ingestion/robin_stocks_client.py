"""Read-only Robinhood ingestion adapter powered by ``robin_stocks`` (zero password storage).

Uses interactive terminal login (or a previously cached session pickle under ``~/.tokens/``)
and reads only account profile, holdings, portfolio, order history, and dividends.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


class RobinhoodInteractiveLoginRequiredError(RuntimeError):
    """Raised when no cached robin_stocks session exists in a non-interactive shell."""


def _default_pickle_path(pickle_name: str = "robinhood") -> Path:
    tokens_dir = Path.home() / ".tokens"
    prefixed = tokens_dir / f"robinhood{pickle_name}.pickle"
    if prefixed.exists():
        return prefixed
    return tokens_dir / f"{pickle_name}.pickle"


def interactive_login(*, pickle_name: str = "robinhood") -> dict[str, Any]:
    """Perform interactive terminal login via robin_stocks and cache only the session token."""
    import robin_stocks.robinhood as rh

    if not sys.stdin.isatty():
        raise RobinhoodInteractiveLoginRequiredError(
            "No interactive TTY available. Run "
            "'uv run python -m investment_agent robinhood-login' in your own terminal."
        )
    return rh.login(store_session=True, pickle_name=pickle_name)


def fetch_robin_stocks_bundle(
    *,
    pickle_name: str = "robinhood",
    include_orders: bool = True,
    include_dividends: bool = True,
) -> dict[str, Any]:
    """Fetch read-only accounts, holdings, portfolio, orders, and dividends via robin_stocks."""
    import robin_stocks.robinhood as rh

    pickle_path = _default_pickle_path(pickle_name)
    if not pickle_path.exists() and not sys.stdin.isatty():
        raise RobinhoodInteractiveLoginRequiredError(
            f"No cached Robinhood session found at {pickle_path}. "
            "Run 'uv run python -m investment_agent robinhood-login' in your terminal first."
        )

    rh.login(store_session=True, pickle_name=pickle_name)

    account_profile = rh.profiles.load_account_profile() or {}
    portfolio_profile = rh.profiles.load_portfolio_profile() or {}
    holdings = rh.account.build_holdings() or {}

    orders: list[dict[str, Any]] = []
    if include_orders:
        raw_orders = rh.orders.get_all_stock_orders() or []
        orders = [o for o in raw_orders if isinstance(o, dict)][:200]

    dividends: list[dict[str, Any]] = []
    if include_dividends:
        raw_divs = rh.account.get_dividends() or []
        dividends = [d for d in raw_divs if isinstance(d, dict)][:200]

    accounts: list[dict[str, Any]] = []
    if isinstance(account_profile, dict) and account_profile:
        acct_copy = dict(account_profile)
        if "cash" not in acct_copy and isinstance(account_profile.get("portfolio_cash"), str):
            acct_copy["cash"] = account_profile["portfolio_cash"]
        accounts.append(acct_copy)

    return {
        "accounts": accounts,
        "holdings": holdings,
        "portfolio": portfolio_profile if isinstance(portfolio_profile, dict) else {},
        "orders": orders,
        "dividends": dividends,
    }
