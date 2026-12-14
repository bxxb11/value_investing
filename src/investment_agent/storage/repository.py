"""Repository protocol, in-memory store, and Supabase configuration helper."""

from __future__ import annotations

import os
from typing import Protocol

from pydantic import BaseModel

from investment_agent.models.domain import (
    Account,
    DataQualityIssue,
    PortfolioSnapshot,
    Transaction,
)


class SupabaseConfig(BaseModel):
    """Connection settings for Supabase PostgreSQL loaded from environment variables."""

    url: str | None = None
    service_role_key: str | None = None
    db_url: str | None = None

    @classmethod
    def from_env(cls) -> SupabaseConfig:
        """Read Supabase settings from environment without hardcoding secrets."""
        raw_url = (os.environ.get("SUPABASE_URL") or "").strip()
        if raw_url and "://" not in raw_url and "." not in raw_url:
            raw_url = f"https://{raw_url}.supabase.co"
        return cls(
            url=raw_url or None,
            service_role_key=os.environ.get("SUPABASE_SERVICE_ROLE_KEY"),
            db_url=os.environ.get("SUPABASE_DB_URL"),
        )

    @property
    def is_configured(self) -> bool:
        """Return True when either REST credentials or direct DB URL is set."""
        return bool((self.url and self.service_role_key) or self.db_url)


class PortfolioRepository(Protocol):
    """Storage interface shared by local/test memory store and Phase 2 Postgres backend."""

    def upsert_accounts(self, accounts: list[Account]) -> None: ...

    def append_transactions(self, transactions: list[Transaction]) -> int: ...

    def list_transactions(self) -> list[Transaction]: ...

    def save_snapshot(self, snapshot: PortfolioSnapshot) -> None: ...

    def latest_snapshot(self) -> PortfolioSnapshot | None: ...

    def log_dq_issues(self, issues: list[DataQualityIssue]) -> None: ...


class InMemoryPortfolioRepository:
    """Deterministic in-memory repository for unit tests and offline CLI runs."""

    def __init__(self) -> None:
        self._accounts: dict[str, Account] = {}
        self._transactions: dict[str, Transaction] = {}
        self._snapshots: list[PortfolioSnapshot] = []
        self._dq_logs: list[DataQualityIssue] = []

    def upsert_accounts(self, accounts: list[Account]) -> None:
        for acct in accounts:
            self._accounts[acct.account_id] = acct

    def append_transactions(self, transactions: list[Transaction]) -> int:
        inserted = 0
        for tx in transactions:
            if tx.fingerprint not in self._transactions:
                self._transactions[tx.fingerprint] = tx
                inserted += 1
        return inserted

    def list_transactions(self) -> list[Transaction]:
        return list(self._transactions.values())

    def save_snapshot(self, snapshot: PortfolioSnapshot) -> None:
        self._snapshots.append(snapshot)
        self.log_dq_issues(snapshot.dq_report.issues)

    def latest_snapshot(self) -> PortfolioSnapshot | None:
        return self._snapshots[-1] if self._snapshots else None

    def log_dq_issues(self, issues: list[DataQualityIssue]) -> None:
        self._dq_logs.extend(issues)

    @property
    def dq_logs(self) -> list[DataQualityIssue]:
        return list(self._dq_logs)
