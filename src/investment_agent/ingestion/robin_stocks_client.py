"""Read-only Robinhood ingestion adapter powered by ``robin_stocks`` (zero password storage).

Uses interactive terminal login (or a previously cached session pickle under ``~/.tokens/``)
and reads only account profiles (Individual, Roth IRA, Traditional IRA), holdings,
portfolios, order history, and dividends.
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


def _friendly_rh_account_name(acct: dict[str, Any], acct_num: str) -> str:
    existing = acct.get("account_name") or acct.get("display_name") or acct.get("name")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    raw_type = str(
        acct.get("brokerage_account_type") or acct.get("account_type") or acct.get("type") or ""
    ).lower()
    suffix = f" ({acct_num})" if acct_num else ""
    if "roth" in raw_type:
        return f"Robinhood Roth IRA{suffix}"
    if "rollover" in raw_type:
        return f"Robinhood Rollover IRA{suffix}"
    if "traditional" in raw_type or "ira" in raw_type:
        return f"Robinhood Traditional IRA{suffix}"
    return f"Robinhood Individual{suffix}"


def _extract_acct_num(acct: dict[str, Any]) -> str:
    raw = acct.get("account_number") or acct.get("rhs_account_number") or acct.get("id") or ""
    text = str(raw).strip()
    if not text and isinstance(acct.get("url"), str):
        text = acct["url"].rstrip("/").rsplit("/", 1)[-1]
    return text


_COMPLETED_ORDER_STATES = {"", "filled", "completed", "paid", "settled", "executed"}
_VOID_DIVIDEND_STATES = {"voided", "reverted", "cancelled", "canceled"}


def _resolve_instrument_symbol(
    rh: Any,
    inst_url: Any,
    instrument_cache: dict[str, dict[str, Any]],
) -> str | None:
    """Resolve a Robinhood instrument URL to its uppercase ticker symbol using a shared cache."""
    if not isinstance(inst_url, str) or not inst_url.strip():
        return None
    cache_key = inst_url.strip()
    inst_data = instrument_cache.get(cache_key)
    if inst_data is None:
        try:
            fetched = rh.stocks.get_instrument_by_url(cache_key) or {}
            inst_data = fetched if isinstance(fetched, dict) else {}
        except Exception:
            inst_data = {}
        instrument_cache[cache_key] = inst_data
    symbol = str(inst_data.get("symbol") or "").strip().upper()
    return symbol or None


def fetch_robin_stocks_bundle(
    *,
    pickle_name: str = "robinhood",
    include_orders: bool = True,
    include_dividends: bool = True,
    include_options: bool = True,
    max_orders: int | None = None,
    max_dividends: int | None = None,
) -> dict[str, Any]:
    """Fetch read-only multi-account (Taxable + Roth IRA) holdings, orders, options & dividends."""
    import robin_stocks.robinhood as rh

    pickle_path = _default_pickle_path(pickle_name)
    if not pickle_path.exists() and not sys.stdin.isatty():
        raise RobinhoodInteractiveLoginRequiredError(
            f"No cached Robinhood session found at {pickle_path}. "
            "Run 'uv run python -m investment_agent robinhood-login' in your terminal first."
        )

    rh.login(store_session=True, pickle_name=pickle_name)

    try:
        raw_accounts = rh.profiles.load_account_profile(dataType="results") or []
    except TypeError:
        raw_accounts = rh.profiles.load_account_profile() or []

    if isinstance(raw_accounts, dict):
        raw_accounts = [raw_accounts]
    elif not isinstance(raw_accounts, list):
        raw_accounts = []

    accounts: list[dict[str, Any]] = []
    account_url_to_num: dict[str, str] = {}
    for acct in raw_accounts:
        if not isinstance(acct, dict) or not acct:
            continue
        if acct.get("permanently_deactivated") is True or acct.get("deactivated") is True:
            continue
        acct_copy = dict(acct)
        acct_num = _extract_acct_num(acct_copy)
        if acct_num and "account_number" not in acct_copy:
            acct_copy["account_number"] = acct_num
        if isinstance(acct_copy.get("url"), str) and acct_num:
            account_url_to_num[acct_copy["url"].rstrip("/")] = acct_num
        if "cash" not in acct_copy and isinstance(acct_copy.get("portfolio_cash"), str):
            acct_copy["cash"] = acct_copy["portfolio_cash"]
        acct_copy["account_name"] = _friendly_rh_account_name(acct_copy, acct_num)
        accounts.append(acct_copy)

    # Fetch positions per account so Roth IRA & Individual stay cleanly separated
    instrument_cache: dict[str, dict[str, Any]] = {}
    price_cache: dict[str, str | None] = {}
    positions: list[dict[str, Any]] = []
    orders: list[dict[str, Any]] = []
    option_orders: list[dict[str, Any]] = []
    seen_order_ids: set[str] = set()
    seen_option_order_ids: set[str] = set()

    for acct in accounts:
        acct_num = str(acct.get("account_number") or "").strip() or None
        raw_positions = rh.account.get_open_stock_positions(account_number=acct_num) or []
        for item in raw_positions:
            if not isinstance(item, dict):
                continue
            inst_url = item.get("instrument")
            if not isinstance(inst_url, str) or not inst_url:
                continue
            inst_data = instrument_cache.get(inst_url)
            if inst_data is None:
                inst_data = rh.stocks.get_instrument_by_url(inst_url) or {}
                instrument_cache[inst_url] = inst_data
            symbol = str(inst_data.get("symbol") or "").strip().upper()
            if not symbol:
                continue
            if symbol not in price_cache:
                prices = rh.stocks.get_latest_price(symbol) or []
                price_cache[symbol] = str(prices[0]) if prices and prices[0] is not None else None

            pos_acct = str(item.get("account_number") or acct_num or "").strip()
            positions.append(
                {
                    "symbol": symbol,
                    "account_number": pos_acct,
                    "quantity": item.get("quantity"),
                    "average_buy_price": item.get("average_buy_price"),
                    "price": price_cache[symbol],
                    "type": inst_data.get("type") or "",
                }
            )

        if include_orders:
            acct_orders = rh.orders.get_all_stock_orders(account_number=acct_num) or []
            for ord_item in acct_orders:
                if not isinstance(ord_item, dict):
                    continue
                state = str(ord_item.get("state") or "").strip().lower()
                if state and state not in _COMPLETED_ORDER_STATES:
                    continue
                ord_id = str(ord_item.get("id") or "").strip()
                if ord_id:
                    if ord_id in seen_order_ids:
                        continue
                    seen_order_ids.add(ord_id)

                ord_copy = dict(ord_item)
                mapped_acct = (
                    account_url_to_num.get(ord_copy["account"].rstrip("/"))
                    if isinstance(ord_copy.get("account"), str)
                    else None
                )
                if mapped_acct:
                    ord_copy["account_number"] = mapped_acct
                elif acct_num and not ord_copy.get("account_number"):
                    ord_copy["account_number"] = acct_num

                if not ord_copy.get("symbol"):
                    resolved_sym = _resolve_instrument_symbol(
                        rh, ord_copy.get("instrument"), instrument_cache
                    )
                    if resolved_sym:
                        ord_copy["symbol"] = resolved_sym
                orders.append(ord_copy)

        if include_options and hasattr(rh.orders, "get_all_option_orders"):
            try:
                acct_opt_orders = rh.orders.get_all_option_orders(account_number=acct_num) or []
            except Exception:
                acct_opt_orders = []
            for opt_item in acct_opt_orders:
                if not isinstance(opt_item, dict):
                    continue
                state = str(opt_item.get("state") or "").strip().lower()
                if state and state not in _COMPLETED_ORDER_STATES:
                    continue
                opt_id = str(opt_item.get("id") or "").strip()
                if opt_id:
                    if opt_id in seen_option_order_ids:
                        continue
                    seen_option_order_ids.add(opt_id)
                opt_copy = dict(opt_item)
                mapped_acct = (
                    account_url_to_num.get(opt_copy["account"].rstrip("/"))
                    if isinstance(opt_copy.get("account"), str)
                    else None
                )
                if mapped_acct:
                    opt_copy["account_number"] = mapped_acct
                elif acct_num and not opt_copy.get("account_number"):
                    opt_copy["account_number"] = acct_num
                option_orders.append(opt_copy)

    # Fallback if get_open_stock_positions returned empty for single-account legacy mocks
    legacy_holdings: dict[str, Any] = {}
    if not positions and len(accounts) <= 1:
        legacy_holdings = rh.account.build_holdings() or {}

    portfolio_profile = rh.profiles.load_portfolio_profile() or {}

    dividends: list[dict[str, Any]] = []
    if include_dividends:
        raw_divs = rh.account.get_dividends() or []
        for d in raw_divs:
            if not isinstance(d, dict):
                continue
            d_state = str(d.get("state") or "").strip().lower()
            if d_state in _VOID_DIVIDEND_STATES:
                continue
            d_copy = dict(d)
            if not d_copy.get("account_number") and isinstance(d_copy.get("account"), str):
                mapped = account_url_to_num.get(d_copy["account"].rstrip("/"))
                if mapped:
                    d_copy["account_number"] = mapped
            if not d_copy.get("symbol"):
                resolved_sym = _resolve_instrument_symbol(
                    rh, d_copy.get("instrument"), instrument_cache
                )
                if resolved_sym:
                    d_copy["symbol"] = resolved_sym
            dividends.append(d_copy)

    if max_orders is not None:
        orders = orders[:max_orders]
    if max_dividends is not None:
        dividends = dividends[:max_dividends]

    payload: dict[str, Any] = {
        "accounts": accounts,
        "portfolio": portfolio_profile if isinstance(portfolio_profile, dict) else {},
        "orders": orders,
        "option_orders": option_orders,
        "dividends": dividends,
    }
    if positions:
        payload["positions"] = positions
    else:
        payload["holdings"] = legacy_holdings
    return payload
