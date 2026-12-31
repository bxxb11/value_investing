"""Supabase PostgREST repository adapter for persistent PostgreSQL storage."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from investment_agent.decisions.journal import DecisionLog
from investment_agent.models.domain import (
    Account,
    CashBalance,
    DataQualityIssue,
    DataQualityReport,
    DataQualitySeverity,
    DataQualityStatus,
    MarketPrice,
    PortfolioSnapshot,
    Position,
    Transaction,
)
from investment_agent.pdi.models import PDIRecommendation
from investment_agent.portfolio.aggregator import aggregate_positions
from investment_agent.portfolio.reconciler import reconcile_portfolio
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
        headers = {
            "apikey": self.api_key,
            "Content-Type": "application/json",
            "Prefer": prefer,
        }
        if not self.api_key.startswith("sb_secret_"):
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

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
        total_inserted = 0
        chunk_size = 200
        for idx in range(0, len(transactions), chunk_size):
            chunk = transactions[idx : idx + chunk_size]
            rows = [tx.model_dump(mode="json") for tx in chunk]
            result = self._request(
                "POST",
                "transactions",
                json_body=rows,
                params={"on_conflict": "fingerprint"},
                prefer="resolution=ignore-duplicates,return=representation",
            )
            if isinstance(result, list):
                total_inserted += len(result)
        return total_inserted

    def delete_null_symbol_transactions(self, transactions: list[Transaction]) -> int:
        """Delete legacy null-symbol rows superseded by incoming rows with resolved symbols."""
        grouped: dict[tuple[str, str], set[str]] = {}
        for tx in transactions:
            if tx.broker_tx_id and tx.broker_tx_id.strip() and tx.symbol and tx.symbol.strip():
                key = (tx.broker.value, tx.account_id)
                grouped.setdefault(key, set()).add(tx.broker_tx_id.strip())
        if not grouped:
            return 0

        total_deleted = 0
        chunk_size = 50
        for (broker_val, acct_id), tx_ids in grouped.items():
            sorted_ids = sorted(tx_ids)
            for idx in range(0, len(sorted_ids), chunk_size):
                chunk = sorted_ids[idx : idx + chunk_size]
                in_values = ",".join(
                    '"' + bid.replace("\\", "\\\\").replace('"', '\\"') + '"' for bid in chunk
                )
                result = self._request(
                    "DELETE",
                    "transactions",
                    params={
                        "broker": f"eq.{broker_val}",
                        "account_id": f"eq.{acct_id}",
                        "symbol": "is.null",
                        "broker_tx_id": f"in.({in_values})",
                    },
                    prefer="return=representation",
                )
                if isinstance(result, list):
                    total_deleted += len(result)
        return total_deleted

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
        gate_to_db_action = {
            "GREEN_BUY_ZONE": "Accumulate",
            "GREEN_STARTER": "Accumulate",
            "YELLOW_ANTI_FOMO": "Hold",
            "PROFIT_TAKE_TRIM": "Trim",
            "GRAY_DATA_MISSING": "Hold",
            "EXIT_KILL_CRITERIA": "Exit / Review",
            "CIRCUIT_BREAKER_HOLD": "Exit / Review",
        }
        rows = []
        for rec in recommendations:
            if rec.action is not None:
                db_action = rec.action.value
                note = rec.conflict_resolution_note
            elif rec.satellite_gate is not None:
                db_action = gate_to_db_action.get(rec.satellite_gate.value, "Hold")
                prefix = f"[{rec.satellite_gate.value}]"
                note = (
                    f"{prefix} {rec.conflict_resolution_note}".strip()
                    if prefix not in rec.conflict_resolution_note
                    else rec.conflict_resolution_note
                )
            else:
                db_action = "Hold"
                note = rec.conflict_resolution_note
            rows.append(
                {
                    "snapshot_id": snapshot_id,
                    "symbol": rec.symbol,
                    "action": db_action,
                    "resolution_priority": rec.resolution_priority.value,
                    "conflict_note": note,
                    "rationale": "; ".join(rec.evidence),
                    "risks": "; ".join(rec.core_risks),
                    "confidence": rec.confidence.value,
                    "re_eval_trigger": rec.re_eval_trigger,
                    "as_of": rec.as_of.isoformat(),
                }
            )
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

    def save_market_prices(self, prices: list[MarketPrice]) -> int:
        """Upsert daily closing prices into ``market_prices``."""
        if not prices:
            return 0
        rows = [mp.model_dump(mode="json") for mp in prices]
        result = self._request(
            "POST",
            "market_prices",
            json_body=rows,
            params={"on_conflict": "symbol,price_date,source"},
            prefer="resolution=merge-duplicates,return=representation",
        )
        return len(result) if isinstance(result, list) else len(rows)

    def list_accounts(self, *, active_only: bool = True) -> list[Account]:
        """Return accounts stored in Supabase."""
        params: dict[str, str] = {"order": "account_id.asc"}
        if active_only:
            params["is_active"] = "eq.true"
        rows = self._request("GET", "accounts", params=params) or []
        return [Account.model_validate(row) for row in rows]

    def list_transactions(self, *, limit: int = 1000) -> list[Transaction]:
        """Return normalized ledger transactions ordered newest-first."""
        rows = (
            self._request(
                "GET",
                "transactions",
                params={"order": "tx_date.desc,id.desc", "limit": str(limit)},
            )
            or []
        )
        return [Transaction.model_validate(row) for row in rows]

    def list_all_transactions(
        self,
        *,
        broker: str | None = None,
        max_rows: int = 10000,
    ) -> list[Transaction]:
        """Paginate through all persisted transactions (optionally filtered by broker)."""
        all_rows: list[Transaction] = []
        offset = 0
        while len(all_rows) < max_rows:
            page_size = min(1000, max_rows - len(all_rows))
            params: dict[str, str] = {
                "order": "tx_date.desc,id.desc",
                "offset": str(offset),
                "limit": str(page_size),
            }
            if broker:
                params["broker"] = f"eq.{broker.lower()}"
            rows = self._request("GET", "transactions", params=params) or []
            if not isinstance(rows, list) or not rows:
                break
            all_rows.extend(Transaction.model_validate(row) for row in rows)
            if len(rows) < page_size:
                break
            offset += len(rows)
        return all_rows

    def latest_snapshot(
        self,
        *,
        passed_only: bool = True,
        active_brokers: list[str] | None = None,
    ) -> tuple[int, PortfolioSnapshot] | None:
        """Reconstruct the latest persisted PortfolioSnapshot along with its row ID."""
        params: dict[str, str] = {"order": "as_of.desc,id.desc", "limit": "1"}
        if passed_only:
            params["dq_status"] = "neq.blocked"

        snap_rows = self._request("GET", "portfolio_snapshots", params=params) or []
        if not snap_rows:
            return None

        snap_row = snap_rows[0]
        snapshot_id = int(snap_row["id"])
        broker_filter = {b.lower() for b in active_brokers} if active_brokers else None

        all_accounts = self.list_accounts(active_only=True)
        accounts = (
            [a for a in all_accounts if a.broker.value in broker_filter]
            if broker_filter
            else all_accounts
        )

        pos_rows = (
            self._request(
                "GET",
                "positions",
                params={"snapshot_id": f"eq.{snapshot_id}", "order": "id.asc"},
            )
            or []
        )
        positions = [Position.model_validate(r) for r in pos_rows]
        if broker_filter:
            positions = [p for p in positions if p.broker.value in broker_filter]

        cash_rows = (
            self._request(
                "GET",
                "cash_balances",
                params={"snapshot_id": f"eq.{snapshot_id}", "order": "id.asc"},
            )
            or []
        )
        cash_balances = [CashBalance.model_validate(r) for r in cash_rows]
        if broker_filter:
            cash_balances = [c for c in cash_balances if c.broker.value in broker_filter]

        dq_rows = (
            self._request(
                "GET",
                "data_quality_logs",
                params={"snapshot_id": f"eq.{snapshot_id}", "order": "id.asc"},
            )
            or []
        )
        dq_issues = [DataQualityIssue.model_validate(r) for r in dq_rows]

        reconciliation = reconcile_portfolio(positions, cash_balances)
        aggregated = aggregate_positions(positions, reconciliation.net_liquidation_value)

        persisted_status = DataQualityStatus(snap_row["dq_status"])
        has_critical = any(i.severity == DataQualitySeverity.CRITICAL for i in dq_issues)
        dq_passed = persisted_status != DataQualityStatus.BLOCKED and not has_critical
        checked_at = datetime.fromisoformat(str(snap_row["as_of"]).replace("Z", "+00:00"))
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=UTC)

        dq_report = DataQualityReport(
            passed=dq_passed,
            status=persisted_status,
            issues=dq_issues,
            checked_at=checked_at,
        )

        basis_dates = snap_row.get("broker_basis_dates") or {}
        if broker_filter and isinstance(basis_dates, dict):
            basis_dates = {k: v for k, v in basis_dates.items() if k.lower() in broker_filter}

        snapshot = PortfolioSnapshot(
            as_of=checked_at,
            accounts=accounts,
            positions=positions,
            aggregated_positions=aggregated,
            cash_balances=cash_balances,
            net_liquidation_value=reconciliation.net_liquidation_value,
            invested_value=reconciliation.invested_value,
            total_cash=reconciliation.total_cash,
            net_external_contributions=Decimal(
                str(snap_row.get("net_external_contributions", "0"))
            ),
            broker_basis_dates=basis_dates if isinstance(basis_dates, dict) else {},
            reconciliation=reconciliation,
            dq_report=dq_report,
        )
        return snapshot_id, snapshot

    def list_snapshot_history(
        self,
        *,
        limit: int = 90,
        passed_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Return chronological portfolio snapshot summary rows for NLV/drawdown curves."""
        params: dict[str, str] = {
            "select": (
                "id,as_of,net_liquidation_value,invested_value,total_cash,"
                "net_external_contributions,reconciliation_passed,dq_status"
            ),
            "order": "as_of.desc,id.desc",
            "limit": str(limit),
        }
        if passed_only:
            params["dq_status"] = "neq.blocked"
        rows = self._request("GET", "portfolio_snapshots", params=params) or []
        # Return oldest-first for charting
        return list(reversed(rows))

    def list_decision_logs(self, *, limit: int = 100) -> list[DecisionLog]:
        """Return recorded decision logs ordered newest-first."""
        rows = (
            self._request(
                "GET",
                "decision_logs",
                params={"order": "created_at.desc,id.desc", "limit": str(limit)},
            )
            or []
        )
        entries: list[DecisionLog] = []
        for row in rows:
            entries.append(
                DecisionLog(
                    symbol=str(row["symbol"]),
                    decision_state=row["decision_state"],
                    recommended_action=str(row.get("recommended_action") or ""),
                    executed_price=(
                        Decimal(str(row["executed_price"]))
                        if row.get("executed_price") is not None
                        else None
                    ),
                    executed_quantity=(
                        Decimal(str(row["executed_quantity"]))
                        if row.get("executed_quantity") is not None
                        else None
                    ),
                    executed_at=row.get("executed_at"),
                    reminder_condition=row.get("reminder_condition"),
                    rejection_reason=row.get("rejection_reason"),
                    pre_trade_challenge_notes=str(row.get("pre_trade_challenge_notes") or ""),
                    created_at=row.get("created_at") or datetime.now(UTC),
                )
            )
        return entries

