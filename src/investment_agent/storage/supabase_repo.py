"""Supabase PostgREST repository adapter for persistent PostgreSQL storage."""

from __future__ import annotations

from typing import Any

import httpx

from investment_agent.decisions.journal import DecisionLog
from investment_agent.models.domain import (
    Account,
    DataQualityIssue,
    PortfolioSnapshot,
    Transaction,
)
from investment_agent.pdi.models import PDIRecommendation
from investment_agent.storage.repository import SupabaseConfig


class SupabasePortfolioRepository:
    """Persist portfolio snapshots, transactions, recommendations, and logs to Supabase."""

    def __init__(
        self,
        config: SupabaseConfig,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        if not (config.url and config.service_role_key):
            raise ValueError(
                "SupabasePortfolioRepository requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY."
            )
        self.base_url = config.url.rstrip("/") + "/rest/v1"
        self.api_key = config.service_role_key
        self._client = client

    def _headers(self, *, prefer: str = "return=representation") -> dict[str, str]:
        return {
            "apikey": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Prefer": prefer,
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, str] | None = None,
        prefer: str = "return=representation",
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        if self._client is not None:
            resp = self._client.request(
                method,
                url,
                headers=self._headers(prefer=prefer),
                json=json_body,
                params=params,
                timeout=20.0,
            )
        else:
            with httpx.Client(timeout=20.0) as client:
                resp = client.request(
                    method,
                    url,
                    headers=self._headers(prefer=prefer),
                    json=json_body,
                    params=params,
                )
        resp.raise_for_status()
        if not resp.content:
            return None
        return resp.json()

    def upsert_accounts(self, accounts: list[Account]) -> None:
        if not accounts:
            return
        rows = [acct.model_dump(mode="json") for acct in accounts]
        self._request(
            "POST",
            "accounts",
            json_body=rows,
            params={"on_conflict": "account_id"},
            prefer="resolution=merge-duplicates,return=minimal",
        )

    def append_transactions(self, transactions: list[Transaction]) -> int:
        if not transactions:
            return 0
        rows = [tx.model_dump(mode="json") for tx in transactions]
        result = self._request(
            "POST",
            "transactions",
            json_body=rows,
            params={"on_conflict": "fingerprint"},
            prefer="resolution=ignore-duplicates,return=representation",
        )
        return len(result) if isinstance(result, list) else 0

    def save_snapshot(self, snapshot: PortfolioSnapshot) -> int | None:
        self.upsert_accounts(snapshot.accounts)
        snap_row = {
            "as_of": snapshot.as_of.isoformat(),
            "net_liquidation_value": str(snapshot.net_liquidation_value),
            "invested_value": str(snapshot.invested_value),
            "total_cash": str(snapshot.total_cash),
            "net_external_contributions": str(snapshot.net_external_contributions),
            "reconciliation_passed": snapshot.reconciliation.passed,
            "dq_status": snapshot.dq_report.status.value,
            "broker_basis_dates": snapshot.broker_basis_dates,
        }
        inserted = self._request("POST", "portfolio_snapshots", json_body=snap_row)
        snapshot_id = inserted[0]["id"] if isinstance(inserted, list) and inserted else None

        if snapshot_id is not None and snapshot.positions:
            pos_rows = [
                {**pos.model_dump(mode="json"), "snapshot_id": snapshot_id}
                for pos in snapshot.positions
            ]
            self._request("POST", "positions", json_body=pos_rows, prefer="return=minimal")

        if snapshot_id is not None and snapshot.cash_balances:
            cash_rows = [
                {**cash.model_dump(mode="json"), "snapshot_id": snapshot_id}
                for cash in snapshot.cash_balances
            ]
            self._request("POST", "cash_balances", json_body=cash_rows, prefer="return=minimal")

        if snapshot.dq_report.issues:
            self.log_dq_issues(snapshot.dq_report.issues, snapshot_id=snapshot_id)

        return snapshot_id

    def log_dq_issues(
        self,
        issues: list[DataQualityIssue],
        *,
        snapshot_id: int | None = None,
    ) -> None:
        if not issues:
            return
        rows = [{**issue.model_dump(mode="json"), "snapshot_id": snapshot_id} for issue in issues]
        self._request("POST", "data_quality_logs", json_body=rows, prefer="return=minimal")

    def save_recommendations(
        self,
        snapshot_id: int,
        recommendations: list[PDIRecommendation],
    ) -> None:
        if not recommendations:
            return
        rows = [
            {
                "snapshot_id": snapshot_id,
                "symbol": rec.symbol,
                "action": rec.action.value,
                "resolution_priority": rec.resolution_priority.value,
                "conflict_note": rec.conflict_resolution_note,
                "rationale": "; ".join(rec.evidence),
                "risks": "; ".join(rec.core_risks),
                "confidence": rec.confidence.value,
                "re_eval_trigger": rec.re_eval_trigger,
                "as_of": rec.as_of.isoformat(),
            }
            for rec in recommendations
        ]
        self._request("POST", "recommendations", json_body=rows, prefer="return=minimal")

    def save_decision_log(self, entry: DecisionLog) -> None:
        row = {
            "symbol": entry.symbol,
            "decision_state": entry.decision_state.value,
            "executed_price": str(entry.executed_price)
            if entry.executed_price is not None
            else None,
            "executed_quantity": (
                str(entry.executed_quantity) if entry.executed_quantity is not None else None
            ),
            "executed_at": entry.executed_at.isoformat() if entry.executed_at else None,
            "reminder_condition": entry.reminder_condition,
            "rejection_reason": entry.rejection_reason,
            "pre_trade_challenge_notes": entry.pre_trade_challenge_notes,
        }
        self._request("POST", "decision_logs", json_body=row, prefer="return=minimal")
