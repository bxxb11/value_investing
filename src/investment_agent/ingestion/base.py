"""Shared parsing helpers and deterministic transaction fingerprinting."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

_MISSING_TOKENS = {"", "--", "---", "n/a", "na", "null", "none", "pending"}
_DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%Y/%m/%d")


def parse_decimal(raw: str | None) -> Decimal | None:
    """Parse currency/number strings including accounting negatives like ($1,234.56)."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if cleaned.lower() in _MISSING_TOKENS:
        return None

    is_negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        is_negative = True
        cleaned = cleaned[1:-1].strip()

    cleaned = cleaned.replace("$", "").replace(",", "").replace("+", "").replace("%", "").strip()
    if cleaned.lower() in _MISSING_TOKENS:
        return None

    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Unable to parse decimal value from {raw!r}") from exc

    return -abs(value) if is_negative else value


def parse_date(raw: str | None) -> date | None:
    """Parse common broker CSV date strings into a date object."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() in _MISSING_TOKENS:
        return None

    # Strip trailing time portion if ISO datetime string is passed
    if "T" in cleaned:
        cleaned = cleaned.split("T", 1)[0]

    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unsupported date format: {raw!r}")


def normalize_symbol(raw: str | None) -> str | None:
    """Normalize ticker symbols (uppercase, strip Fidelity '**' core suffix)."""
    if raw is None:
        return None
    cleaned = raw.strip().upper()
    if not cleaned or cleaned.lower() in _MISSING_TOKENS:
        return None
    cleaned = re.sub(r"\*+$", "", cleaned).strip()
    return cleaned or None


def build_transaction_fingerprint(
    *,
    broker: str,
    account_id: str,
    tx_date: date,
    tx_type: str,
    symbol: str | None,
    quantity: Decimal | None,
    price: Decimal | None,
    net_amount: Decimal,
    broker_tx_id: str | None = None,
    occurrence_index: int = 0,
) -> str:
    """Build a deterministic SHA-256 fingerprint for transaction deduplication.

    When ``broker_tx_id`` is present, the fingerprint anchors on it; otherwise it uses
    canonical normalized fields plus ``occurrence_index`` within the batch so two identical
    same-day fills in one CSV stay distinct while re-importing the same CSV produces the
    exact same fingerprints.
    """
    norm_qty = f"{quantity.normalize()}" if quantity is not None else ""
    norm_price = f"{price.normalize()}" if price is not None else ""
    norm_amount = f"{net_amount.quantize(Decimal('0.0001'))}"
    norm_sym = symbol or ""

    if broker_tx_id and broker_tx_id.strip():
        payload = "|".join(
            [
                broker.lower(),
                account_id.strip(),
                broker_tx_id.strip(),
                tx_date.isoformat(),
                tx_type,
                norm_sym,
                norm_amount,
            ]
        )
    else:
        payload = "|".join(
            [
                broker.lower(),
                account_id.strip(),
                tx_date.isoformat(),
                tx_type,
                norm_sym,
                norm_qty,
                norm_price,
                norm_amount,
                str(occurrence_index),
            ]
        )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
