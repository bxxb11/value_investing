"""Fidelity CSV parsers for positions and transaction history exports."""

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

FIDELITY_CASH_SYMBOLS = {"SPAXX", "FDRXX", "FCASH", "FZFXX", "CORE", "USD"}
_DISCLAIMER_PREFIXES = (
    "the data and information",
    "brokerage services",
    "fidelity brokerage",
    "date downloaded",
    "informational purposes",
)


def _is_footer_or_blank(row: list[str]) -> bool:
    if not row or all(not cell.strip() for cell in row):
        return True
    first = row[0].strip().lower()
    return any(first.startswith(prefix) for prefix in _DISCLAIMER_PREFIXES)


def _infer_fidelity_account_type(account_name: str, account_id: str) -> AccountType:
    lowered = f"{account_name} {account_id}".lower()
    if "roth" in lowered:
        return AccountType.ROTH_IRA
    if "rollover" in lowered:
        return AccountType.ROLLOVER_IRA
    if "traditional" in lowered or "ira" in lowered:
        return AccountType.TRADITIONAL_IRA
    if "individual" in lowered or "brokerage" in lowered or "tod" in lowered:
        return AccountType.TAXABLE
    return AccountType.UNKNOWN


def _infer_fidelity_asset_type(symbol: str, security_type: str, description: str) -> AssetType:
    combined = f"{security_type} {description}".lower()
    if symbol in FIDELITY_CASH_SYMBOLS or "money market" in combined or combined.strip() == "cash":
        return AssetType.CASH
    if "etf" in combined or "exchange traded" in combined or "s&p 500" in combined:
        return AssetType.ETF
    if "mutual fund" in combined or (len(symbol) == 5 and symbol.endswith("X")):
        return AssetType.MUTUAL_FUND
    if "option" in combined or "call" in combined or "put" in combined:
        return AssetType.OPTION
    return AssetType.EQUITY


def _map_fidelity_tx_type(action: str, description: str, net_amount: Decimal) -> TransactionType:
    text = f"{action} {description}".lower()
    if "you bought" in text or "reinvestment" in text or text.startswith("bought"):
        return TransactionType.BUY
    if "you sold" in text or text.startswith("sold"):
        return TransactionType.SELL
    if "dividend" in text:
        return TransactionType.DIVIDEND
    if "interest" in text:
        return TransactionType.INTEREST
    if "tax" in text or "withheld" in text:
        return TransactionType.TAX
    if "fee" in text or "commission" in text:
        return TransactionType.FEE
    if "split" in text:
        return TransactionType.SPLIT
    if any(
        kw in text
        for kw in (
            "electronic funds transfer",
            "eft",
            "wire",
            "ach",
            "deposit",
            "transfer",
            "journal",
        )
    ):
        if net_amount < Decimal("0") or "withdrawal" in text or "sent" in text or "out" in text:
            return TransactionType.WITHDRAWAL
        return TransactionType.DEPOSIT
    return TransactionType.OTHER


def _canonical_account_id(raw_account_number: str) -> str:
    cleaned = raw_account_number.strip().replace(" ", "_")
    if cleaned.lower().startswith("fidelity_"):
        return cleaned
    return f"fidelity_{cleaned}"


def parse_fidelity_positions_csv(
    path: Path | str,
    *,
    as_of: datetime | None = None,
    account_types: dict[str, AccountType] | None = None,
) -> tuple[list[Account], list[Position], list[CashBalance]]:
    """Parse a Fidelity Positions CSV export into Accounts, Positions, and CashBalances."""
    file_path = Path(path)
    snapshot_ts = as_of or datetime.now(UTC)
    source_label = f"csv:{file_path.name}"
    content = file_path.read_text(encoding="utf-8-sig")

    rows = list(csv.reader(io.StringIO(content)))
    header_idx = None
    for idx, row in enumerate(rows):
        normalized = [col.strip().lower() for col in row]
        if "symbol" in normalized and any("account" in col for col in normalized):
            header_idx = idx
            break
    if header_idx is None:
        raise ValueError(f"Could not find Fidelity positions CSV header in {file_path}")

    headers = [h.strip() for h in rows[header_idx]]
    accounts_map: dict[str, Account] = {}
    positions: list[Position] = []
    cash_balances: list[CashBalance] = []

    for raw_row in rows[header_idx + 1 :]:
        if _is_footer_or_blank(raw_row):
            continue
        padded = raw_row + [""] * max(0, len(headers) - len(raw_row))
        record = dict(zip(headers, padded[: len(headers)], strict=False))

        raw_account_num = (record.get("Account Number") or record.get("Account") or "").strip()
        account_name = (record.get("Account Name") or "").strip()
        raw_symbol = record.get("Symbol") or ""
        description = (record.get("Description") or "").strip()

        if not raw_account_num:
            continue
        if (
            raw_symbol.strip().lower() == "pending activity"
            or "pending activity" in description.lower()
        ):
            continue

        symbol = normalize_symbol(raw_symbol)
        if not symbol:
            continue

        account_id = _canonical_account_id(raw_account_num)
        acct_type = (
            account_types.get(account_id)
            if account_types and account_id in account_types
            else _infer_fidelity_account_type(account_name, account_id)
        )
        if account_id not in accounts_map:
            accounts_map[account_id] = Account(
                account_id=account_id,
                broker=Broker.FIDELITY,
                account_name=account_name or raw_account_num,
                account_type=acct_type,
            )

        security_type = (record.get("Type") or "").strip()
        asset_type = _infer_fidelity_asset_type(symbol, security_type, description)

        quantity = parse_decimal(record.get("Quantity"))
        market_price = parse_decimal(record.get("Last Price"))
        market_value = parse_decimal(record.get("Current Value"))
        avg_cost = parse_decimal(
            record.get("Average Cost Basis") or record.get("Cost Basis Per Share")
        )
        total_cost = parse_decimal(record.get("Cost Basis Total"))
        if avg_cost is None and total_cost is not None and quantity not in (None, Decimal("0")):
            avg_cost = (total_cost / quantity).quantize(Decimal("0.000001"))

        unrealized_pnl = parse_decimal(
            record.get("Total Gain/Loss Dollar") or record.get("Unrealized Gain/Loss")
        )

        if asset_type == AssetType.CASH:
            cash_amount = market_value if market_value is not None else (quantity or Decimal("0"))
            cash_balances.append(
                CashBalance(
                    account_id=account_id,
                    broker=Broker.FIDELITY,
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
                broker=Broker.FIDELITY,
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


def parse_fidelity_transactions_csv(path: Path | str) -> list[Transaction]:
    """Parse a Fidelity Accounts_History CSV export into canonical Transactions."""
    file_path = Path(path)
    source_label = f"csv:{file_path.name}"
    content = file_path.read_text(encoding="utf-8-sig")
    rows = list(csv.reader(io.StringIO(content)))

    header_idx = None
    for idx, row in enumerate(rows):
        normalized = [col.strip().lower() for col in row]
        if "run date" in normalized and "action" in normalized:
            header_idx = idx
            break
    if header_idx is None:
        raise ValueError(f"Could not find Fidelity transactions CSV header in {file_path}")

    headers = [h.strip() for h in rows[header_idx]]
    transactions: list[Transaction] = []
    occurrence_counter: Counter[tuple[str, ...]] = Counter()

    for raw_row in rows[header_idx + 1 :]:
        if _is_footer_or_blank(raw_row):
            continue
        padded = raw_row + [""] * max(0, len(headers) - len(raw_row))
        record = dict(zip(headers, padded[: len(headers)], strict=False))

        tx_date = parse_date(record.get("Run Date"))
        if tx_date is None:
            continue

        raw_account = (record.get("Account Number") or record.get("Account") or "").strip()
        if not raw_account:
            continue
        account_id = _canonical_account_id(raw_account)

        action = (record.get("Action") or "").strip()
        description = (
            record.get("Security Description") or record.get("Description") or ""
        ).strip()
        symbol = normalize_symbol(record.get("Symbol"))
        quantity = parse_decimal(record.get("Quantity"))
        price = parse_decimal(record.get("Price ($)") or record.get("Price"))
        commission = parse_decimal(
            record.get("Commission ($)") or record.get("Commission")
        ) or Decimal("0")
        fees = parse_decimal(record.get("Fees ($)") or record.get("Fees")) or Decimal("0")
        total_fees = abs(commission) + abs(fees)
        net_amount = parse_decimal(record.get("Amount ($)") or record.get("Amount"))
        if net_amount is None:
            continue

        settle_date = parse_date(record.get("Settlement Date"))
        tx_type = _map_fidelity_tx_type(action, description, net_amount)
        broker_tx_id = (record.get("Transaction ID") or "").strip() or None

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
            broker=Broker.FIDELITY.value,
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
                broker=Broker.FIDELITY,
                broker_tx_id=broker_tx_id,
                tx_date=tx_date,
                settle_date=settle_date,
                symbol=symbol,
                tx_type=tx_type,
                quantity=quantity,
                price=price,
                fees=total_fees,
                net_amount=net_amount,
                currency="USD",
                description=f"{action} - {description}".strip(" -"),
                source=source_label,
            )
        )

    return transactions
