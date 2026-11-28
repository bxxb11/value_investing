"""Robinhood CSV parsers for positions and activity/transaction exports."""

from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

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

ROBINHOOD_CASH_SYMBOLS = {"CASH", "USD", "SWEEP", "BROKERAGE_CASH"}


def _canonical_rh_account_id(raw_account_id: str | None) -> str:
    cleaned = (raw_account_id or "individual").strip().replace(" ", "_")
    if cleaned.lower().startswith("robinhood_"):
        return cleaned
    return f"robinhood_{cleaned}"


def _infer_rh_account_type(account_name: str, account_id: str) -> AccountType:
    lowered = f"{account_name} {account_id}".lower()
    if "roth" in lowered:
        return AccountType.ROTH_IRA
    if "traditional" in lowered or "ira" in lowered:
        return AccountType.TRADITIONAL_IRA
    return AccountType.TAXABLE


def _infer_rh_asset_type(symbol: str, asset_type_raw: str) -> AssetType:
    lowered = asset_type_raw.strip().lower()
    if symbol in ROBINHOOD_CASH_SYMBOLS or lowered == "cash":
        return AssetType.CASH
    if lowered == "etf":
        return AssetType.ETF
    if lowered == "option":
        return AssetType.OPTION
    if lowered == "mutual_fund":
        return AssetType.MUTUAL_FUND
    return AssetType.EQUITY


def _map_rh_trans_code(trans_code: str, description: str, net_amount: Decimal) -> TransactionType:
    code = trans_code.strip().upper()
    desc = description.lower()
    if code in {"BUY", "BTO", "BTC"} or "bought" in desc:
        return TransactionType.BUY
    if code in {"SELL", "STC", "STO"} or "sold" in desc:
        return TransactionType.SELL
    if code in {"CDIV", "DIV", "MDIV"} or "dividend" in desc:
        return TransactionType.DIVIDEND
    if code in {"INT", "MINT", "SLIP"} or "interest" in desc:
        return TransactionType.INTEREST
    if code in {"DTAX", "TAX", "WHT"} or "withholding" in desc:
        return TransactionType.TAX
    if code in {"FEE", "AFEE", "GOLD"}:
        return TransactionType.FEE
    if code in {"SPL", "SPLIT"}:
        return TransactionType.SPLIT
    if code in {"ACH", "RTP", "WIRE", "ACAT", "XFER"} or "ach" in desc or "transfer" in desc:
        if net_amount < Decimal("0") or "withdrawal" in desc:
            return TransactionType.WITHDRAWAL
        return TransactionType.DEPOSIT
    return TransactionType.OTHER


def parse_robinhood_positions_csv(
    path: Path | str,
    *,
    as_of: datetime | None = None,
    account_types: dict[str, AccountType] | None = None,
) -> tuple[list[Account], list[Position], list[CashBalance]]:
    """Parse a Robinhood positions CSV export into Accounts, Positions, and CashBalances."""
    file_path = Path(path)
    snapshot_ts = as_of or datetime.now(UTC)
    source_label = f"csv:{file_path.name}"
    content = file_path.read_text(encoding="utf-8-sig")

    reader = csv.DictReader(io.StringIO(content))
    if not reader.fieldnames:
        raise ValueError(f"Empty Robinhood positions CSV: {file_path}")

    accounts_map: dict[str, Account] = {}
    positions: list[Position] = []
    cash_balances: list[CashBalance] = []

    for row in reader:
        if not row or all(not (v or "").strip() for v in row.values()):
            continue

        raw_symbol = row.get("Symbol") or row.get("Instrument") or ""
        symbol = normalize_symbol(raw_symbol)
        if not symbol:
            continue

        raw_acct = row.get("Account Number") or row.get("Account") or "individual"
        account_name = (row.get("Account Name") or "Robinhood Individual").strip()
        account_id = _canonical_rh_account_id(raw_acct)
        acct_type = (
            account_types.get(account_id)
            if account_types and account_id in account_types
            else _infer_rh_account_type(account_name, account_id)
        )
        if account_id not in accounts_map:
            accounts_map[account_id] = Account(
                account_id=account_id,
                broker=Broker.ROBINHOOD,
                account_name=account_name,
                account_type=acct_type,
            )

        asset_type = _infer_rh_asset_type(symbol, row.get("Asset Type") or "")
        quantity = parse_decimal(row.get("Quantity") or row.get("Shares"))
        avg_cost = parse_decimal(row.get("Average Cost") or row.get("Average Cost Basis"))
        market_price = parse_decimal(row.get("Current Price") or row.get("Last Price"))
        market_value = parse_decimal(row.get("Market Value") or row.get("Equity"))
        unrealized_pnl = parse_decimal(row.get("Total Return") or row.get("Unrealized P&L"))

        if asset_type == AssetType.CASH:
            cash_amount = market_value if market_value is not None else (quantity or Decimal("0"))
            cash_balances.append(
                CashBalance(
                    account_id=account_id,
                    broker=Broker.ROBINHOOD,
                    bucket=CashBucket.UNCLASSIFIED_CASH,
                    symbol=symbol,
                    amount=cash_amount,
                    currency="USD",
                    as_of=snapshot_ts,
                    source=source_label,
                )
            )
            continue

        if market_value is None:
            if quantity is not None and market_price is not None:
                market_value = (quantity * market_price).quantize(Decimal("0.0001"))
            else:
                market_value = Decimal("0")

        positions.append(
            Position(
                account_id=account_id,
                broker=Broker.ROBINHOOD,
                account_type=acct_type,
                symbol=symbol,
                asset_type=asset_type,
                quantity=quantity,
                average_cost=avg_cost,
                market_price=market_price,
                market_value=market_value,
                unrealized_pnl=unrealized_pnl,
                currency="USD",
                as_of=snapshot_ts,
                source=source_label,
            )
        )

    return list(accounts_map.values()), positions, cash_balances


def parse_robinhood_transactions_csv(
    path: Path | str,
    *,
    default_account_id: str = "robinhood_individual",
) -> list[Transaction]:
    """Parse a Robinhood Activity CSV export (supports multi-line quoted descriptions)."""
    file_path = Path(path)
    source_label = f"csv:{file_path.name}"
    content = file_path.read_text(encoding="utf-8-sig")

    reader = csv.DictReader(io.StringIO(content))
    if not reader.fieldnames:
        raise ValueError(f"Empty Robinhood transactions CSV: {file_path}")

    transactions: list[Transaction] = []
    occurrence_counter: Counter[tuple[str, ...]] = Counter()

    for row in reader:
        if not row or all(not (v or "").strip() for v in row.values()):
            continue

        tx_date = parse_date(row.get("Activity Date"))
        if tx_date is None:
            continue

        raw_acct = (row.get("Account Number") or row.get("Account") or "").strip()
        account_id = _canonical_rh_account_id(raw_acct) if raw_acct else default_account_id
        settle_date = parse_date(row.get("Settle Date"))
        symbol = normalize_symbol(row.get("Instrument") or row.get("Symbol"))
        description = " ".join((row.get("Description") or "").split())
        trans_code = (row.get("Trans Code") or "").strip()
        quantity = parse_decimal(row.get("Quantity"))
        price = parse_decimal(row.get("Price"))
        net_amount = parse_decimal(row.get("Amount"))
        if net_amount is None:
            continue

        tx_type = _map_rh_trans_code(trans_code, description, net_amount)
        broker_tx_id = (row.get("Transaction ID") or "").strip() or None

        dedup_key = (
            account_id,
            tx_date.isoformat(),
            tx_type.value,
            symbol or "",
            str(quantity or ""),
            str(price or ""),
            str(net_amount),
        )
        occurrence_idx = occurrence_counter[dedup_key]
        occurrence_counter[dedup_key] += 1

        fingerprint = build_transaction_fingerprint(
            broker=Broker.ROBINHOOD.value,
            account_id=account_id,
            tx_date=tx_date,
            tx_type=tx_type.value,
            symbol=symbol,
            quantity=quantity,
            price=price,
            net_amount=net_amount,
            broker_tx_id=broker_tx_id,
            occurrence_index=occurrence_idx,
        )

        transactions.append(
            Transaction(
                fingerprint=fingerprint,
                account_id=account_id,
                broker=Broker.ROBINHOOD,
                broker_tx_id=broker_tx_id,
                tx_date=tx_date,
                settle_date=settle_date,
                symbol=symbol,
                tx_type=tx_type,
                quantity=quantity,
                price=price,
                fees=Decimal("0"),
                net_amount=net_amount,
                currency="USD",
                description=f"{trans_code} - {description}".strip(" -"),
                source=source_label,
            )
        )

    return transactions
