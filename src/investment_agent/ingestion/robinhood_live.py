"""Normalize live Robinhood MCP / API payloads into canonical domain entities.

Supports both:
1. ``robinhood-for-agents`` (Standard Official MCP & Web Mode) payload shapes.
2. ``robinhood-mcp`` / ``robin_stocks`` dict-of-dicts payload shapes.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from investment_agent.ingestion.base import (
    build_transaction_fingerprint,
    normalize_symbol,
    parse_date,
    parse_decimal,
)
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    CashBucket,
    Position,
    Transaction,
    TransactionType,
)

BROAD_ETF_SYMBOLS = {
    "VOO",
    "VTI",
    "SPY",
    "QQQ",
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
}

_CASH_SYMBOLS = {"CASH", "USD", "SWEEP", "BROKERAGE_CASH"}
_COMPLETED_ORDER_STATES = {"", "filled", "completed", "paid", "settled", "executed"}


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
        for nested_key in ("amount", "value", "price"):
            if nested_key in val:
                return _to_decimal(val[nested_key])
    return None


def _to_date(val: Any, *, default: date | None = None) -> date | None:
    if val is None:
        return default
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str):
        cleaned = val.strip()
        if not cleaned:
            return default
        if " " in cleaned and "T" not in cleaned:
            cleaned = cleaned.split(" ", 1)[0]
        return parse_date(cleaned)
    return default


def _canonical_rh_account_id(raw_account_id: Any) -> str:
    text = str(raw_account_id or "individual").strip()
    if text.startswith(("http://", "https://")):
        text = text.rstrip("/").rsplit("/", 1)[-1]
    cleaned = text.replace(" ", "_")
    if not cleaned:
        cleaned = "individual"
    if cleaned.lower().startswith("robinhood_"):
        return cleaned
    return f"robinhood_{cleaned}"


def _resolve_rh_account_type(
    raw_type: str,
    account_name: str,
    account_id: str,
    account_types: dict[str, AccountType] | None = None,
) -> AccountType:
    if account_types:
        if account_id in account_types:
            return account_types[account_id]
        if (
            "robinhood_taxable" in account_types
            and "ira" not in f"{raw_type} {account_name}".lower()
        ):
            return account_types["robinhood_taxable"]

    combined = f"{raw_type} {account_name} {account_id}".lower()
    if "roth" in combined:
        return AccountType.ROTH_IRA
    if "rollover" in combined:
        return AccountType.ROLLOVER_IRA
    if "traditional" in combined or "ira" in combined:
        return AccountType.TRADITIONAL_IRA
    return AccountType.TAXABLE


def _infer_asset_type(symbol: str, raw_type: str) -> AssetType:
    lowered = raw_type.strip().lower()
    if symbol in _CASH_SYMBOLS or lowered == "cash":
        return AssetType.CASH
    if "etf" in lowered or symbol in BROAD_ETF_SYMBOLS:
        return AssetType.ETF
    if "mutual" in lowered:
        return AssetType.MUTUAL_FUND
    if "option" in lowered:
        return AssetType.OPTION
    if lowered in {"stock", "equity", "adr", ""}:
        return AssetType.EQUITY
    return AssetType.EQUITY


def _map_live_tx_type(
    raw_side_or_type: str,
    description: str,
    net_amount: Decimal,
) -> TransactionType:
    code = raw_side_or_type.strip().lower()
    desc = description.lower()
    if code in {"buy", "bto", "btc"} or "bought" in desc:
        return TransactionType.BUY
    if code in {"sell", "stc", "sto"} or "sold" in desc:
        return TransactionType.SELL
    if code in {"dividend", "cdiv", "mdiv", "div"} or "dividend" in desc:
        return TransactionType.DIVIDEND
    if code in {"interest", "int", "mint", "slip"} or "interest" in desc:
        return TransactionType.INTEREST
    if code in {"tax", "dtax", "wht"} or "withholding" in desc:
        return TransactionType.TAX
    if code in {"fee", "afee", "gold"} or "fee" in desc:
        return TransactionType.FEE
    if code in {"split", "spl"}:
        return TransactionType.SPLIT
    if code in {"deposit", "ach_deposit"}:
        return TransactionType.DEPOSIT
    if code in {"withdrawal", "ach_withdrawal"}:
        return TransactionType.WITHDRAWAL
    if code in {"ach", "rtp", "wire", "transfer", "acat"} or "transfer" in desc or "ach" in desc:
        return TransactionType.WITHDRAWAL if net_amount < Decimal("0") else TransactionType.DEPOSIT
    return TransactionType.OTHER


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def normalize_robinhood_payload(
    payload: dict[str, Any],
    *,
    as_of: datetime | None = None,
    source: str = "mcp:robinhood",
    account_types: dict[str, AccountType] | None = None,
) -> tuple[list[Account], list[Position], list[CashBalance], list[Transaction]]:
    """Normalize a Robinhood MCP/API JSON bundle into canonical domain models.

    Handles both list-oriented payloads from ``robinhood-for-agents`` (Standard & Web modes)
    and symbol-keyed dict payloads from ``robinhood-mcp`` / ``robin_stocks``.
    """
    snapshot_ts = as_of or datetime.now(UTC)

    # 1. Normalize Accounts
    raw_accounts_input = _first_present(payload, "accounts", "account")
    raw_accounts: list[dict[str, Any]]
    if isinstance(raw_accounts_input, list):
        raw_accounts = [a for a in raw_accounts_input if isinstance(a, dict)]
    elif isinstance(raw_accounts_input, dict):
        raw_accounts = [raw_accounts_input]
    else:
        raw_accounts = []

    accounts_map: dict[str, Account] = {}
    account_cash_fallback: dict[str, Decimal] = {}

    for item in raw_accounts:
        raw_acct_num = _first_present(item, "account_number", "account_id", "id", "account")
        acct_id = _canonical_rh_account_id(raw_acct_num)
        acct_name = str(
            _first_present(item, "account_name", "name", "display_name") or "Robinhood Account"
        ).strip()
        raw_acct_type = str(
            _first_present(item, "brokerage_account_type", "account_type", "type") or ""
        )
        acct_type = _resolve_rh_account_type(raw_acct_type, acct_name, acct_id, account_types)

        if acct_id not in accounts_map:
            accounts_map[acct_id] = Account(
                account_id=acct_id,
                broker=Broker.ROBINHOOD,
                account_name=acct_name,
                account_type=acct_type,
                currency=str(item.get("currency") or "USD").upper(),
                is_active=bool(item.get("is_active", True)),
            )

        acct_cash_val = _to_decimal(
            _first_present(
                item,
                "cash",
                "portfolio_cash",
                "cash_available_for_withdrawal",
                "buying_power",
            )
        )
        if acct_cash_val is not None:
            account_cash_fallback[acct_id] = acct_cash_val

    default_account_id = next(iter(accounts_map), "robinhood_individual")

    def _ensure_account(raw_acct_num: Any) -> Account:
        acct_id = (
            _canonical_rh_account_id(raw_acct_num)
            if raw_acct_num is not None and str(raw_acct_num).strip()
            else default_account_id
        )
        if acct_id not in accounts_map:
            acct_type = _resolve_rh_account_type("", "Robinhood Account", acct_id, account_types)
            accounts_map[acct_id] = Account(
                account_id=acct_id,
                broker=Broker.ROBINHOOD,
                account_name="Robinhood Account",
                account_type=acct_type,
            )
        return accounts_map[acct_id]

    # 2. Normalize Positions (lists OR robin_stocks dict keyed by symbol)
    positions: list[Position] = []
    cash_balances: list[CashBalance] = []

    raw_positions_input = _first_present(
        payload,
        "positions",
        "holdings",
        "stock_positions",
        "equity_positions",
    )
    position_items: list[dict[str, Any]] = []
    if isinstance(raw_positions_input, list):
        position_items = [p for p in raw_positions_input if isinstance(p, dict)]
    elif isinstance(raw_positions_input, dict):
        # Supports {"holdings": {"MSFT": {...}}} OR {"holdings": {"positions": [...]}}
        nested = _first_present(raw_positions_input, "positions", "holdings", "results")
        if isinstance(nested, list):
            position_items = [p for p in nested if isinstance(p, dict)]
        else:
            for key, val in raw_positions_input.items():
                if isinstance(val, dict):
                    merged = dict(val)
                    merged.setdefault("symbol", key)
                    position_items.append(merged)

    for row in position_items:
        raw_symbol = _first_present(row, "symbol", "ticker", "instrument_symbol")
        if raw_symbol is None and isinstance(row.get("instrument"), dict):
            raw_symbol = row["instrument"].get("symbol")
        symbol = normalize_symbol(str(raw_symbol) if raw_symbol is not None else None)
        if not symbol:
            continue

        acct = _ensure_account(_first_present(row, "account_number", "account_id", "account"))
        raw_asset_type = str(
            _first_present(row, "asset_type", "instrument_type", "type", "security_type") or ""
        )
        asset_type = _infer_asset_type(symbol, raw_asset_type)

        quantity = _to_decimal(_first_present(row, "quantity", "shares", "qty"))
        avg_cost = _to_decimal(
            _first_present(row, "average_cost", "average_buy_price", "avg_cost", "cost_basis")
        )
        market_price = _to_decimal(
            _first_present(
                row,
                "market_price",
                "current_price",
                "last_trade_price",
                "last_price",
                "price",
            )
        )
        market_value = _to_decimal(_first_present(row, "market_value", "equity"))
        unrealized_pnl = _to_decimal(
            _first_present(row, "unrealized_pnl", "open_pnl", "total_return", "equity_change")
        )

        if asset_type == AssetType.CASH:
            cash_amt = market_value if market_value is not None else (quantity or Decimal("0"))
            cash_balances.append(
                CashBalance(
                    account_id=acct.account_id,
                    broker=Broker.ROBINHOOD,
                    bucket=CashBucket.UNCLASSIFIED_CASH,
                    symbol=symbol,
                    amount=cash_amt.quantize(Decimal("0.0001")),
                    currency=str(row.get("currency") or "USD").upper(),
                    as_of=snapshot_ts,
                    source=source,
                )
            )
            continue

        if quantity is not None and quantity == Decimal("0"):
            continue

        if market_value is None:
            if quantity is not None and market_price is not None:
                market_value = (quantity * market_price).quantize(Decimal("0.0001"))
            else:
                market_value = Decimal("0")
        else:
            market_value = market_value.quantize(Decimal("0.0001"))

        if unrealized_pnl is None and quantity is not None and avg_cost is not None:
            unrealized_pnl = (market_value - (quantity * avg_cost)).quantize(Decimal("0.0001"))

        positions.append(
            Position(
                account_id=acct.account_id,
                broker=Broker.ROBINHOOD,
                account_type=acct.account_type,
                symbol=symbol,
                asset_type=asset_type,
                quantity=quantity,
                average_cost=avg_cost,
                market_price=market_price,
                market_value=market_value,
                unrealized_pnl=unrealized_pnl,
                currency=str(row.get("currency") or "USD").upper(),
                as_of=snapshot_ts,
                source=source,
            )
        )

    # 3. Normalize Cash Balances (avoid double-counting balances / account / portfolio)
    raw_cash_input = _first_present(payload, "cash_balances", "balances")
    if isinstance(raw_cash_input, list) and raw_cash_input:
        for item in raw_cash_input:
            if not isinstance(item, dict):
                continue
            acct = _ensure_account(_first_present(item, "account_number", "account_id", "account"))
            amount = _to_decimal(
                _first_present(
                    item, "amount", "cash", "portfolio_cash", "cash_available_for_withdrawal"
                )
            )
            if amount is None:
                continue
            cash_balances.append(
                CashBalance(
                    account_id=acct.account_id,
                    broker=Broker.ROBINHOOD,
                    bucket=CashBucket(item.get("bucket", CashBucket.UNCLASSIFIED_CASH.value)),
                    symbol=normalize_symbol(str(item.get("symbol") or "CASH")) or "CASH",
                    amount=amount.quantize(Decimal("0.0001")),
                    currency=str(item.get("currency") or "USD").upper(),
                    as_of=snapshot_ts,
                    source=source,
                )
            )
    elif not cash_balances:
        if account_cash_fallback:
            for acct_id, amount in account_cash_fallback.items():
                cash_balances.append(
                    CashBalance(
                        account_id=acct_id,
                        broker=Broker.ROBINHOOD,
                        bucket=CashBucket.UNCLASSIFIED_CASH,
                        symbol="CASH",
                        amount=amount.quantize(Decimal("0.0001")),
                        currency="USD",
                        as_of=snapshot_ts,
                        source=source,
                    )
                )
        elif isinstance(payload.get("portfolio"), dict):
            port_dict = payload["portfolio"]
            port_cash = _to_decimal(
                _first_present(
                    port_dict,
                    "cash",
                    "portfolio_cash",
                    "withdrawable_amount",
                    "excess_margin",
                )
            )
            if port_cash is not None:
                acct = _ensure_account(
                    _first_present(port_dict, "account_number", "account_id", "account")
                )
                cash_balances.append(
                    CashBalance(
                        account_id=acct.account_id,
                        broker=Broker.ROBINHOOD,
                        bucket=CashBucket.UNCLASSIFIED_CASH,
                        symbol="CASH",
                        amount=port_cash.quantize(Decimal("0.0001")),
                        currency="USD",
                        as_of=snapshot_ts,
                        source=source,
                    )
                )

    # 4. Normalize Transactions (orders + transactions + dividends)
    raw_tx_items: list[dict[str, Any]] = []
    for key in ("transactions", "activity", "orders", "dividends"):
        block = payload.get(key)
        if isinstance(block, list):
            for entry in block:
                if isinstance(entry, dict):
                    merged = dict(entry)
                    if key == "dividends":
                        merged.setdefault("tx_type", "dividend")
                    raw_tx_items.append(merged)

    transactions: list[Transaction] = []
    occurrence_counter: Counter[tuple[str, ...]] = Counter()

    for row in raw_tx_items:
        state = str(_first_present(row, "state", "status") or "").strip().lower()
        if state and state not in _COMPLETED_ORDER_STATES:
            continue

        acct = _ensure_account(_first_present(row, "account_number", "account_id", "account"))
        executions = row.get("executions")
        last_exec = (
            executions[-1]
            if isinstance(executions, list) and executions and isinstance(executions[-1], dict)
            else None
        )
        raw_date = _first_present(
            row,
            "tx_date",
            "activity_date",
            "executed_at",
            "last_transaction_at",
            "paid_at",
            "payable_date",
            "updated_at",
            "created_at",
            "date",
        )
        if raw_date is None and last_exec is not None:
            raw_date = last_exec.get("timestamp")
        tx_date = _to_date(raw_date, default=snapshot_ts.date())
        if tx_date is None:
            continue

        raw_settle = _first_present(row, "settle_date", "settlement_date")
        if raw_settle is None and last_exec is not None:
            raw_settle = last_exec.get("settlement_date")
        settle_date = _to_date(raw_settle)

        raw_symbol = _first_present(row, "symbol", "ticker", "instrument_symbol")
        if raw_symbol is None and isinstance(row.get("instrument"), dict):
            raw_symbol = row["instrument"].get("symbol")
        symbol = normalize_symbol(str(raw_symbol) if raw_symbol is not None else None)
        raw_kind = str(
            _first_present(row, "tx_type", "side", "trans_code", "type", "direction") or ""
        )
        description = str(_first_present(row, "description", "memo", "notes") or "").strip()

        quantity = _to_decimal(
            _first_present(row, "cumulative_quantity", "quantity", "shares", "qty")
        )
        price = _to_decimal(_first_present(row, "average_price", "price", "execution_price"))
        fees = _to_decimal(_first_present(row, "fees", "fee")) or Decimal("0")
        net_amount = _to_decimal(
            _first_present(row, "net_amount", "amount", "executed_notional", "total_amount")
        )
        if net_amount is None and quantity is not None and price is not None:
            gross = (quantity * price).quantize(Decimal("0.0001"))
            net_amount = -gross if raw_kind.strip().lower() in {"buy", "bto", "btc"} else gross
        if net_amount is None:
            continue

        tx_type = _map_live_tx_type(raw_kind, description, net_amount)
        if tx_type == TransactionType.BUY and net_amount > Decimal("0"):
            net_amount = -abs(net_amount)
        elif tx_type == TransactionType.SELL and net_amount < Decimal("0"):
            net_amount = abs(net_amount)

        broker_tx_id_raw = _first_present(row, "broker_tx_id", "transaction_id", "order_id", "id")
        broker_tx_id = str(broker_tx_id_raw).strip() if broker_tx_id_raw else None

        dedup_key = (
            acct.account_id,
            tx_date.isoformat(),
            tx_type.value,
            symbol or "",
            str(quantity or ""),
            str(price or ""),
            str(net_amount),
        )
        occ_idx = occurrence_counter[dedup_key]
        occurrence_counter[dedup_key] += 1

        fingerprint = build_transaction_fingerprint(
            broker=Broker.ROBINHOOD.value,
            account_id=acct.account_id,
            tx_date=tx_date,
            tx_type=tx_type.value,
            symbol=symbol,
            quantity=quantity,
            price=price,
            net_amount=net_amount,
            broker_tx_id=broker_tx_id,
            occurrence_index=occ_idx,
        )

        transactions.append(
            Transaction(
                fingerprint=fingerprint,
                account_id=acct.account_id,
                broker=Broker.ROBINHOOD,
                broker_tx_id=broker_tx_id,
                tx_date=tx_date,
                settle_date=settle_date,
                symbol=symbol,
                tx_type=tx_type,
                quantity=quantity,
                price=price,
                fees=fees,
                net_amount=net_amount.quantize(Decimal("0.0001")),
                currency=str(row.get("currency") or "USD").upper(),
                description=description or raw_kind.upper(),
                source=source,
            )
        )

    # 5. Normalize Option Orders (zero DB schema change: encode OPT:BTO/STO/BTC/STC in description)
    raw_option_orders = payload.get("option_orders")
    if isinstance(raw_option_orders, list):
        for opt_row in raw_option_orders:
            if not isinstance(opt_row, dict):
                continue
            opt_state = str(_first_present(opt_row, "state", "status") or "").strip().lower()
            if opt_state and opt_state not in _COMPLETED_ORDER_STATES:
                continue

            acct = _ensure_account(
                _first_present(opt_row, "account_number", "account_id", "account")
            )
            opt_date = _to_date(
                _first_present(
                    opt_row,
                    "tx_date",
                    "updated_at",
                    "created_at",
                    "executed_at",
                    "date",
                ),
                default=snapshot_ts.date(),
            )
            if opt_date is None:
                continue

            legs = opt_row.get("legs")
            leg_list = [lg for lg in legs if isinstance(lg, dict)] if isinstance(legs, list) else []
            if not leg_list:
                continue

            order_id_raw = _first_present(opt_row, "id", "order_id", "broker_tx_id")
            order_id = str(order_id_raw).strip() if order_id_raw else None
            order_chain_sym = normalize_symbol(
                str(_first_present(opt_row, "chain_symbol", "symbol", "ticker") or "")
            )
            order_qty = _to_decimal(
                _first_present(opt_row, "processed_quantity", "quantity")
            )
            order_price = _to_decimal(_first_present(opt_row, "price", "average_price"))
            order_premium = _to_decimal(_first_present(opt_row, "processed_premium"))
            order_direction = str(opt_row.get("direction") or "").strip().lower()

            for leg_idx, leg in enumerate(leg_list):
                side = str(leg.get("side") or "").strip().lower()
                pos_eff = str(leg.get("position_effect") or "").strip().lower()
                if side == "buy" and pos_eff == "open":
                    opt_code, tx_type = "BTO", TransactionType.BUY
                elif side == "sell" and pos_eff == "open":
                    opt_code, tx_type = "STO", TransactionType.SELL
                elif side == "buy" and pos_eff == "close":
                    opt_code, tx_type = "BTC", TransactionType.BUY
                elif side == "sell" and pos_eff == "close":
                    opt_code, tx_type = "STC", TransactionType.SELL
                else:
                    continue

                leg_execs = leg.get("executions")
                leg_exec = (
                    leg_execs[-1]
                    if isinstance(leg_execs, list)
                    and leg_execs
                    and isinstance(leg_execs[-1], dict)
                    else None
                )
                leg_date = (
                    _to_date(leg_exec.get("timestamp"), default=opt_date)
                    if leg_exec is not None
                    else opt_date
                )
                leg_settle = (
                    _to_date(leg_exec.get("settlement_date")) if leg_exec is not None else None
                )
                leg_qty = (
                    _to_decimal(_first_present(leg_exec, "quantity"))
                    if leg_exec is not None
                    else None
                ) or _to_decimal(leg.get("ratio_quantity")) or order_qty or Decimal("0")
                if len(leg_list) == 1 and order_qty is not None and order_qty > Decimal("0"):
                    leg_qty = order_qty
                if leg_qty <= Decimal("0"):
                    continue

                leg_price = (
                    _to_decimal(leg_exec.get("price")) if leg_exec is not None else None
                ) or order_price or Decimal("0")

                if (
                    len(leg_list) == 1
                    and order_premium is not None
                    and order_premium > Decimal("0")
                ):
                    gross_amt = order_premium.quantize(Decimal("0.0001"))
                else:
                    gross_amt = (leg_qty * leg_price * Decimal("100")).quantize(Decimal("0.0001"))

                if tx_type == TransactionType.BUY or (
                    len(leg_list) == 1 and order_direction == "debit"
                ):
                    net_amount = -abs(gross_amt)
                else:
                    net_amount = abs(gross_amt)

                exp_str = str(
                    _first_present(leg, "expiration_date")
                    or opt_row.get("expiration_date")
                    or ""
                ).strip()[:10]
                strike_dec = _to_decimal(_first_present(leg, "strike_price", "strike"))
                if strike_dec is None:
                    strike_dec = _to_decimal(opt_row.get("strike_price"))
                cp_raw = str(
                    _first_present(leg, "option_type", "type")
                    or opt_row.get("option_type")
                    or ""
                ).strip().lower()
                cp_char = "C" if cp_raw.startswith("c") else ("P" if cp_raw.startswith("p") else "")

                sym_base = order_chain_sym or "OPT"
                if exp_str and strike_dec is not None and cp_char:
                    strike_norm = f"{strike_dec.normalize():f}"
                    contract_sym = f"{sym_base} {exp_str} {strike_norm}{cp_char}"
                else:
                    contract_sym = f"{sym_base} OPT"

                broker_tx_id = (
                    (f"{order_id}:leg{leg_idx}" if len(leg_list) > 1 else order_id)
                    if order_id
                    else None
                )
                dedup_key = (
                    acct.account_id,
                    (leg_date or opt_date).isoformat(),
                    tx_type.value,
                    contract_sym,
                    str(leg_qty),
                    str(leg_price),
                    str(net_amount),
                )
                occ_idx = occurrence_counter[dedup_key]
                occurrence_counter[dedup_key] += 1
                fingerprint = build_transaction_fingerprint(
                    broker=Broker.ROBINHOOD.value,
                    account_id=acct.account_id,
                    tx_date=leg_date or opt_date,
                    tx_type=tx_type.value,
                    symbol=contract_sym,
                    quantity=leg_qty,
                    price=leg_price,
                    net_amount=net_amount,
                    broker_tx_id=broker_tx_id,
                    occurrence_index=occ_idx,
                )
                transactions.append(
                    Transaction(
                        fingerprint=fingerprint,
                        account_id=acct.account_id,
                        broker=Broker.ROBINHOOD,
                        broker_tx_id=broker_tx_id,
                        tx_date=leg_date or opt_date,
                        settle_date=leg_settle,
                        symbol=contract_sym,
                        tx_type=tx_type,
                        quantity=leg_qty,
                        price=leg_price,
                        fees=Decimal("0"),
                        net_amount=net_amount,
                        currency=str(opt_row.get("currency") or "USD").upper(),
                        description=f"OPT:{opt_code} {contract_sym}",
                        source=source,
                    )
                )

    return list(accounts_map.values()), positions, cash_balances, transactions
