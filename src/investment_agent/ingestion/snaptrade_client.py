"""Read-only SnapTrade client reusing ``snaptrade-cli`` local OAuth/API-key profiles.

Reads the user's already-authenticated ``~/.config/snaptrade/settings.json`` (or
``$XDG_CONFIG_HOME/snaptrade/settings.json``) created by ``@snaptrade/snaptrade-cli``
and calls **read-only GET endpoints only** (``/accounts``, ``/accounts/{id}/balances``,
``/accounts/{id}/positions``) to ingest Fidelity (Individual, Roth IRA, Traditional IRA,
Rollover IRA) and any other SnapTrade-connected accounts without storing broker passwords
or exposing any trade/order execution endpoints.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from investment_agent.ingestion.base import normalize_symbol, parse_decimal
from investment_agent.ingestion.fidelity import FIDELITY_CASH_SYMBOLS
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    CashBucket,
    Position,
)

SNAPTRADE_DEFAULT_BASE_URL = "https://api.snaptrade.com/api/v1"
SNAPTRADE_CLI_OAUTH_CLIENT_ID = "lBHki0jPb0OJOca1cTlkHjuWsAGC8m6o2xOib0nN"
_OAUTH_EXPIRY_SKEW_SECONDS = 60

_BROAD_ETF_SYMBOLS = {
    "VOO",
    "VTI",
    "SPY",
    "QQQ",
    "QQQM",
    "IVV",
    "SCHD",
    "VXUS",
    "VT",
    "BND",
    "SGOV",
    "VUG",
    "VTV",
    "IWM",
    "DIA",
    "CGDV",
    "MOAT",
    "IWY",
    "XLK",
    "FXAIX",
    "FSKAX",
    "FTIHX",
}


class SnapTradeAuthError(RuntimeError):
    """Raised when SnapTrade CLI profile credentials are missing or expired."""


def default_snaptrade_settings_path() -> Path:
    """Return the settings.json path used by @snaptrade/snaptrade-cli."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    config_root = Path(xdg) if xdg else (Path.home() / ".config")
    return config_root / "snaptrade" / "settings.json"


def load_snaptrade_profile(
    *,
    profile_name: str | None = None,
    settings_path: Path | None = None,
) -> tuple[str, dict[str, Any], Path]:
    """Load the active (or named) SnapTrade CLI profile from settings.json or env vars."""
    path = settings_path or default_snaptrade_settings_path()
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SnapTradeAuthError(f"Failed to read SnapTrade settings at {path}: {exc}") from exc
        active = profile_name or str(raw.get("activeProfile") or "default")
        profiles = raw.get("profiles") or {}
        profile = dict(profiles.get(active) or {})
        if profile:
            return active, profile, path

    # Fallback to environment variables (useful for CI/headless environments)
    env_token = (os.environ.get("SNAPTRADE_ACCESS_TOKEN") or "").strip()
    if env_token:
        return (
            profile_name or "env",
            {
                "authMode": "oauth",
                "oauthAccessToken": env_token,
                "oauthRefreshToken": (os.environ.get("SNAPTRADE_REFRESH_TOKEN") or "").strip()
                or None,
                "basePath": (os.environ.get("SNAPTRADE_BASE_URL") or "").strip() or None,
            },
            path,
        )

    env_client_id = (os.environ.get("SNAPTRADE_CLIENT_ID") or "").strip()
    env_consumer_key = (os.environ.get("SNAPTRADE_CONSUMER_KEY") or "").strip()
    if env_client_id and env_consumer_key:
        return (
            profile_name or "env",
            {
                "authMode": "apiKey",
                "accountType": (
                    os.environ.get("SNAPTRADE_ACCOUNT_TYPE") or "personal"
                ).strip(),
                "clientId": env_client_id,
                "consumerKey": env_consumer_key,
                "userId": (os.environ.get("SNAPTRADE_USER_ID") or "").strip() or None,
                "userSecret": (os.environ.get("SNAPTRADE_USER_SECRET") or "").strip() or None,
                "basePath": (os.environ.get("SNAPTRADE_BASE_URL") or "").strip() or None,
            },
            path,
        )

    raise SnapTradeAuthError(
        f"No SnapTrade profile found at {path} and no SNAPTRADE_* env vars set. "
        "Run 'snaptrade connect --broker FIDELITY' in your terminal first."
    )


def _save_profile_updates(
    settings_path: Path,
    profile_name: str,
    updates: dict[str, Any],
) -> None:
    if not settings_path.is_file():
        return
    try:
        raw = json.loads(settings_path.read_text(encoding="utf-8"))
        profiles = dict(raw.get("profiles") or {})
        existing = dict(profiles.get(profile_name) or {})
        existing.update(updates)
        profiles[profile_name] = existing
        raw["profiles"] = profiles
        settings_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        os.chmod(settings_path, 0o600)
    except OSError:
        # Non-fatal if settings file is read-only
        pass


def _oauth_token_usable(profile: dict[str, Any]) -> bool:
    token = profile.get("oauthAccessToken")
    if not isinstance(token, str) or not token.strip():
        return False
    expires_raw = profile.get("oauthExpiresAt")
    if not isinstance(expires_raw, str) or not expires_raw.strip():
        return True
    try:
        exp_dt = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=UTC)
        return exp_dt > datetime.now(UTC) + timedelta(seconds=_OAUTH_EXPIRY_SKEW_SECONDS)
    except ValueError:
        return True


def _compute_snaptrade_signature(
    *,
    consumer_key: str,
    request_path: str,
    query_params: dict[str, str],
    request_data: Any = None,
) -> str:
    """Compute SnapTrade HMAC-SHA256 request signature for API-key auth mode."""
    query_str = urlencode(query_params)
    sig_object = {
        "content": request_data,
        "path": request_path,
        "query": query_str,
    }
    sig_content = json.dumps(sig_object, separators=(",", ":"), sort_keys=True)
    digest = hmac.new(
        consumer_key.encode("utf-8"),
        sig_content.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


class SnapTradeReadOnlyClient:
    """Strictly read-only HTTP client for SnapTrade REST API (/api/v1)."""

    def __init__(
        self,
        *,
        profile_name: str | None = None,
        settings_path: Path | None = None,
        client: httpx.Client | None = None,
        timeout: float = 25.0,
    ) -> None:
        self.profile_name, self.profile, self.settings_path = load_snaptrade_profile(
            profile_name=profile_name,
            settings_path=settings_path,
        )
        base = str(self.profile.get("basePath") or SNAPTRADE_DEFAULT_BASE_URL).rstrip("/")
        if not base.endswith("/api/v1"):
            base = f"{base}/api/v1"
        self.base_url = base
        self.issuer_url = base[: -len("/api/v1")]
        self._injected_client = client
        self._timeout = timeout

    def _http_client(self) -> httpx.Client:
        return self._injected_client or httpx.Client(timeout=self._timeout)

    def _ensure_oauth_access_token(self) -> str:
        if _oauth_token_usable(self.profile):
            return str(self.profile["oauthAccessToken"]).strip()

        refresh_token = self.profile.get("oauthRefreshToken")
        if not isinstance(refresh_token, str) or not refresh_token.strip():
            raise SnapTradeAuthError(
                "SnapTrade OAuth access token expired and no refresh token is available. "
                "Run 'snaptrade status' or 'snaptrade accounts' to re-authenticate."
            )

        own_client = self._injected_client is None
        client = self._http_client()
        try:
            meta_resp = client.get(
                f"{self.issuer_url}/.well-known/oauth-authorization-server",
                headers={"Accept": "application/json"},
            )
            meta_resp.raise_for_status()
            token_endpoint = meta_resp.json()["token_endpoint"]

            tok_resp = client.post(
                token_endpoint,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token.strip(),
                    "client_id": SNAPTRADE_CLI_OAUTH_CLIENT_ID,
                },
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
            )
            tok_resp.raise_for_status()
            payload = tok_resp.json()
        except httpx.HTTPError as exc:
            raise SnapTradeAuthError(f"Failed to refresh SnapTrade OAuth token: {exc}") from exc
        finally:
            if own_client:
                client.close()

        new_access = str(payload.get("access_token") or "").strip()
        if not new_access:
            raise SnapTradeAuthError("SnapTrade OAuth refresh response missing access_token.")

        expires_in = int(payload.get("expires_in") or 36000)
        new_exp = (datetime.now(UTC) + timedelta(seconds=expires_in)).isoformat()
        updates: dict[str, Any] = {
            "oauthAccessToken": new_access,
            "oauthExpiresAt": new_exp,
        }
        if payload.get("refresh_token"):
            updates["oauthRefreshToken"] = str(payload["refresh_token"])
        self.profile.update(updates)
        _save_profile_updates(self.settings_path, self.profile_name, updates)
        return new_access

    def _get(self, rel_path: str, *, extra_params: dict[str, str] | None = None) -> Any:
        """Issue a strictly read-only GET request to SnapTrade /api/v1."""
        clean_rel = "/" + rel_path.lstrip("/")
        full_path = f"/api/v1{clean_rel}"
        url = f"{self.base_url}{clean_rel}"
        params: dict[str, str] = dict(extra_params or {})
        headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": "personal-investment-agent/0.1.0",
        }

        auth_mode = str(self.profile.get("authMode") or "").lower()
        if auth_mode == "oauth" or (
            self.profile.get("oauthAccessToken") and not self.profile.get("consumerKey")
        ):
            token = self._ensure_oauth_access_token()
            headers["Authorization"] = f"Bearer {token}"
        else:
            client_id = str(self.profile.get("clientId") or "").strip()
            consumer_key = str(self.profile.get("consumerKey") or "").strip()
            if not (client_id and consumer_key):
                raise SnapTradeAuthError(
                    "SnapTrade profile is missing OAuth token and API key credentials."
                )
            params["clientId"] = client_id
            params["timestamp"] = str(int(time.time()))
            user_id = str(self.profile.get("userId") or "").strip()
            user_secret = str(self.profile.get("userSecret") or "").strip()
            if user_id and user_secret:
                params["userId"] = user_id
                params["userSecret"] = user_secret
            headers["Signature"] = _compute_snaptrade_signature(
                consumer_key=consumer_key,
                request_path=full_path,
                query_params=params,
                request_data=None,
            )

        own_client = self._injected_client is None
        client = self._http_client()
        try:
            resp = client.get(url, params=params or None, headers=headers)
            resp.raise_for_status()
            return resp.json()
        finally:
            if own_client:
                client.close()

    def fetch_bundle(self, *, broker_filter: str | None = "fidelity,schwab") -> dict[str, Any]:
        """Fetch accounts, per-account balances, and per-account positions."""
        raw_accounts = self._get("/accounts") or []
        if not isinstance(raw_accounts, list):
            raw_accounts = []

        raw_filter = (broker_filter or "").strip().lower()
        target_brokers = [
            part.strip() for part in raw_filter.split(",") if part.strip()
        ]
        selected_accounts: list[dict[str, Any]] = []
        for acct in raw_accounts:
            if not isinstance(acct, dict):
                continue
            inst = str(acct.get("institution_name") or acct.get("institution") or "").lower()
            if (
                target_brokers
                and "all" not in target_brokers
                and not any(tb in inst for tb in target_brokers)
            ):
                continue
            selected_accounts.append(acct)

        balances_by_account: dict[str, list[dict[str, Any]]] = {}
        positions_by_account: dict[str, list[dict[str, Any]]] = {}

        for acct in selected_accounts:
            acct_id = str(acct.get("id") or "").strip()
            if not acct_id:
                continue
            try:
                raw_bal = self._get(f"/accounts/{acct_id}/balances") or []
                balances_by_account[acct_id] = raw_bal if isinstance(raw_bal, list) else []
            except httpx.HTTPError:
                balances_by_account[acct_id] = []

            raw_pos: Any = []
            try:
                raw_pos = self._get(f"/accounts/{acct_id}/positions/all") or []
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in {404, 405}:
                    try:
                        raw_pos = self._get(f"/accounts/{acct_id}/positions") or []
                    except httpx.HTTPError:
                        raw_pos = []
                else:
                    raw_pos = []
            except httpx.HTTPError:
                raw_pos = []
            if isinstance(raw_pos, dict) and isinstance(raw_pos.get("results"), list):
                raw_pos = raw_pos["results"]
            positions_by_account[acct_id] = raw_pos if isinstance(raw_pos, list) else []

        return {
            "accounts": selected_accounts,
            "balances_by_account": balances_by_account,
            "positions_by_account": positions_by_account,
        }


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    if isinstance(val, (int, float)):
        return Decimal(str(val))
    if isinstance(val, str):
        return parse_decimal(val)
    if isinstance(val, dict):
        for k in ("amount", "value", "price"):
            if k in val:
                return _to_decimal(val[k])
    return None


def _resolve_snaptrade_broker(institution_name: str) -> Broker:
    lowered = institution_name.strip().lower()
    if "fidelity" in lowered:
        return Broker.FIDELITY
    if "robinhood" in lowered:
        return Broker.ROBINHOOD
    if "schwab" in lowered:
        return Broker.SCHWAB
    raise ValueError(f"Unsupported SnapTrade institution: {institution_name!r}")


def _resolve_snaptrade_account_type(
    raw_type: str,
    account_name: str,
    account_id: str,
    account_types: dict[str, AccountType] | None = None,
) -> AccountType:
    if account_types and account_id in account_types:
        return account_types[account_id]
    combined = f"{raw_type} {account_name} {account_id}".lower()
    if "roth" in combined:
        return AccountType.ROTH_IRA
    if "rollover" in combined:
        return AccountType.ROLLOVER_IRA
    if "traditional" in combined or "ira" in combined:
        return AccountType.TRADITIONAL_IRA
    if "401k" in combined or "401(k)" in combined:
        return AccountType.TRADITIONAL_IRA
    if any(k in combined for k in ("individual", "brokerage", "margin", "cash")):
        return AccountType.TAXABLE
    return AccountType.TAXABLE


def _extract_snaptrade_symbol(pos: dict[str, Any]) -> tuple[str | None, str]:
    """Extract canonical ticker symbol and raw security type from SnapTrade position JSON."""
    raw_type = ""
    raw_sym: Any = None

    # SnapTrade /accounts/{id}/positions/all uses a flat `instrument` object
    inst = pos.get("instrument")
    if isinstance(inst, dict):
        kind = str(inst.get("kind") or inst.get("type") or "")
        raw_type = kind
        if kind.lower() == "option" and isinstance(inst.get("underlying"), dict):
            und = inst["underlying"]
            raw_sym = und.get("raw_symbol") or und.get("symbol")
        else:
            raw_sym = (
                inst.get("raw_symbol")
                or inst.get("symbol")
                or inst.get("description")
            )

    if not raw_sym:
        sym_obj = pos.get("symbol")
        if isinstance(sym_obj, dict):
            nested = sym_obj.get("symbol")
            if isinstance(nested, dict):
                raw_sym = nested.get("raw_symbol") or nested.get("symbol")
                type_obj = nested.get("type")
                if isinstance(type_obj, dict):
                    raw_type = str(type_obj.get("description") or type_obj.get("code") or "")
                elif isinstance(type_obj, str):
                    raw_type = type_obj
            else:
                raw_sym = sym_obj.get("raw_symbol") or nested
                type_obj = sym_obj.get("type")
                if isinstance(type_obj, dict):
                    raw_type = str(type_obj.get("description") or type_obj.get("code") or "")
                elif isinstance(type_obj, str):
                    raw_type = type_obj
        elif isinstance(sym_obj, str):
            raw_sym = sym_obj

    return normalize_symbol(str(raw_sym) if raw_sym is not None else None), raw_type


def _infer_asset_type(symbol: str, raw_type: str, *, cash_equivalent: bool = False) -> AssetType:
    lowered = raw_type.strip().lower()
    if (
        cash_equivalent
        or symbol in FIDELITY_CASH_SYMBOLS
        or symbol in {"CASH", "USD"}
        or "money market" in lowered
        or lowered == "cash"
    ):
        return AssetType.CASH
    if "etf" in lowered or symbol in _BROAD_ETF_SYMBOLS:
        return AssetType.ETF
    if "mutual" in lowered or (len(symbol) == 5 and symbol.endswith("X")):
        return AssetType.MUTUAL_FUND
    if "option" in lowered:
        return AssetType.OPTION
    return AssetType.EQUITY


def normalize_snaptrade_bundle(
    bundle: dict[str, Any],
    *,
    as_of: datetime | None = None,
    source: str = "snaptrade:readonly",
    account_types: dict[str, AccountType] | None = None,
) -> tuple[list[Account], list[Position], list[CashBalance]]:
    """Normalize a SnapTrade accounts/balances/positions bundle into canonical domain models."""
    snapshot_ts = as_of or datetime.now(UTC)
    raw_accounts = bundle.get("accounts") or []
    balances_by_acct = bundle.get("balances_by_account") or {}
    positions_by_acct = bundle.get("positions_by_account") or {}

    accounts: list[Account] = []
    positions: list[Position] = []
    cash_balances: list[CashBalance] = []

    for acct_raw in raw_accounts:
        if not isinstance(acct_raw, dict):
            continue
        snap_id = str(acct_raw.get("id") or "").strip()
        acct_num = str(acct_raw.get("number") or snap_id or "account").strip()
        inst_name = str(acct_raw.get("institution_name") or "Fidelity").strip()
        broker = _resolve_snaptrade_broker(inst_name)
        acct_id = f"{broker.value}_{acct_num.replace(' ', '_')}"
        acct_name = str(acct_raw.get("name") or f"{inst_name} ({acct_num})").strip()
        raw_type = str(acct_raw.get("raw_type") or acct_raw.get("type") or "")
        acct_type = _resolve_snaptrade_account_type(raw_type, acct_name, acct_id, account_types)

        bal_total = acct_raw.get("balance") or {}
        total_currency = "USD"
        if isinstance(bal_total, dict) and isinstance(bal_total.get("total"), dict):
            total_currency = str(bal_total["total"].get("currency") or "USD").upper()

        accounts.append(
            Account(
                account_id=acct_id,
                broker=broker,
                account_name=acct_name,
                account_type=acct_type,
                currency=total_currency,
                is_active=True,
            )
        )

        # Positions for this account
        acct_cash_from_positions = Decimal("0")
        acct_positions_count = 0
        for pos_raw in positions_by_acct.get(snap_id, []):
            if not isinstance(pos_raw, dict):
                continue
            symbol, sec_type = _extract_snaptrade_symbol(pos_raw)
            if not symbol:
                continue
            qty = _to_decimal(pos_raw.get("units") or pos_raw.get("quantity"))
            if qty is not None and qty == Decimal("0"):
                continue
            price = _to_decimal(pos_raw.get("price") or pos_raw.get("market_price"))
            avg_cost = _to_decimal(
                pos_raw.get("average_purchase_price") or pos_raw.get("cost_basis")
            )
            open_pnl = _to_decimal(pos_raw.get("open_pnl") or pos_raw.get("unrealized_pnl"))
            is_cash_eq = bool(pos_raw.get("cash_equivalent"))
            asset_type = _infer_asset_type(symbol, sec_type, cash_equivalent=is_cash_eq)

            explicit_mv = _to_decimal(pos_raw.get("market_value") or pos_raw.get("value"))
            if qty is not None and price is not None:
                mv = (qty * price).quantize(Decimal("0.0001"))
            elif explicit_mv is not None:
                mv = explicit_mv.quantize(Decimal("0.0001"))
                if price is None and qty is not None and qty > Decimal("0"):
                    price = (mv / qty).quantize(Decimal("0.0001"))
            else:
                mv = Decimal("0")

            if asset_type == AssetType.CASH:
                cash_amt = mv if mv > Decimal("0") else (qty or Decimal("0"))
                acct_cash_from_positions += cash_amt
                cash_balances.append(
                    CashBalance(
                        account_id=acct_id,
                        broker=broker,
                        bucket=CashBucket.UNCLASSIFIED_CASH,
                        symbol=symbol,
                        amount=cash_amt.quantize(Decimal("0.0001")),
                        currency=total_currency,
                        as_of=snapshot_ts,
                        source=source,
                    )
                )
                continue

            if open_pnl is None and qty is not None and avg_cost is not None:
                open_pnl = (mv - (qty * avg_cost)).quantize(Decimal("0.0001"))

            positions.append(
                Position(
                    account_id=acct_id,
                    broker=broker,
                    account_type=acct_type,
                    symbol=symbol,
                    asset_type=asset_type,
                    quantity=qty,
                    average_cost=avg_cost,
                    market_price=price,
                    market_value=mv,
                    unrealized_pnl=open_pnl,
                    currency=total_currency,
                    as_of=snapshot_ts,
                    source=source,
                )
            )
            acct_positions_count += 1

        # Cash balances from /balances (skip if already captured via money-market positions)
        acct_cash_total = acct_cash_from_positions
        if acct_cash_from_positions == Decimal("0"):
            bal_rows = balances_by_acct.get(snap_id) or []
            added_cash = False
            for bal in bal_rows:
                if not isinstance(bal, dict):
                    continue
                cash_val = _to_decimal(bal.get("cash"))
                if cash_val is None:
                    continue
                cur_obj = bal.get("currency")
                cur = (
                    str(cur_obj.get("code") or "USD").upper()
                    if isinstance(cur_obj, dict)
                    else str(cur_obj or total_currency).upper()
                )
                amt = cash_val.quantize(Decimal("0.0001"))
                acct_cash_total += amt
                cash_balances.append(
                    CashBalance(
                        account_id=acct_id,
                        broker=broker,
                        bucket=CashBucket.UNCLASSIFIED_CASH,
                        symbol="CASH",
                        amount=amt,
                        currency=cur,
                        as_of=snapshot_ts,
                        source=source,
                    )
                )
                added_cash = True
            if not added_cash:
                total_amt = (
                    _to_decimal(bal_total.get("total")) if isinstance(bal_total, dict) else None
                )
                acct_invested = sum(
                    (p.market_value for p in positions if p.account_id == acct_id),
                    Decimal("0"),
                )
                if total_amt is not None and total_amt >= acct_invested:
                    residual = (total_amt - acct_invested).quantize(Decimal("0.0001"))
                    acct_cash_total += residual
                    cash_balances.append(
                        CashBalance(
                            account_id=acct_id,
                            broker=broker,
                            bucket=CashBucket.UNCLASSIFIED_CASH,
                            symbol="CASH",
                            amount=residual,
                            currency=total_currency,
                            as_of=snapshot_ts,
                            source=source,
                        )
                    )

        # Fallback for employer 401(k) / retirement plans that report total account value
        # in /accounts but do not expose itemized positions via /positions/all.
        total_amt = (
            _to_decimal(bal_total.get("total")) if isinstance(bal_total, dict) else None
        )
        if acct_positions_count == 0 and total_amt is not None and total_amt > acct_cash_total:
            unitemized = (total_amt - acct_cash_total).quantize(Decimal("0.0001"))
            placeholder_sym = (
                "401K_PLAN"
                if ("401k" in acct_name.lower() or "401(k)" in acct_name.lower())
                else f"{broker.value.upper()}_FUND"
            )
            positions.append(
                Position(
                    account_id=acct_id,
                    broker=broker,
                    account_type=acct_type,
                    symbol=placeholder_sym,
                    asset_type=AssetType.MUTUAL_FUND,
                    quantity=Decimal("1"),
                    average_cost=None,
                    market_price=unitemized,
                    market_value=unitemized,
                    unrealized_pnl=None,
                    currency=total_currency,
                    as_of=snapshot_ts,
                    source=source,
                )
            )

    return accounts, positions, cash_balances
