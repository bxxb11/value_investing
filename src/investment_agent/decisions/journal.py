"""Three-state decision recording and persistent JSONL journal (PRD §3.2)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field, model_validator


class DecisionState(StrEnum):
    """Three mandatory interactive decision states from PRD §3.2."""

    EXECUTED_AND_RECORDED = "executed_and_recorded"
    DEFERRED_WITH_REMINDER = "deferred_with_reminder"
    REJECTED_WITH_REASON = "rejected_with_reason"


class DecisionLog(BaseModel):
    """Auditable record of a user's response to a PDI recommendation."""

    symbol: str
    decision_state: DecisionState
    recommended_action: str = ""
    executed_price: Decimal | None = None
    executed_quantity: Decimal | None = None
    executed_at: datetime | None = None
    reminder_condition: str | None = None
    rejection_reason: str | None = None
    pre_trade_challenge_notes: str = ""
    rec_id: str | None = None
    rule_code: str | None = None
    rejection_category: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def _validate_state_fields(self) -> DecisionLog:
        if self.decision_state == DecisionState.EXECUTED_AND_RECORDED:
            if self.executed_price is None or self.executed_quantity is None:
                raise ValueError(
                    "executed_and_recorded decisions require executed_price and executed_quantity."
                )
            if self.executed_at is None:
                self.executed_at = self.created_at
        elif self.decision_state == DecisionState.DEFERRED_WITH_REMINDER:
            if not (self.reminder_condition and self.reminder_condition.strip()):
                raise ValueError(
                    "deferred_with_reminder decisions require a non-empty reminder_condition."
                )
        elif self.decision_state == DecisionState.REJECTED_WITH_REASON and not (
            self.rejection_reason and self.rejection_reason.strip()
        ):
            raise ValueError("rejected_with_reason decisions require a non-empty rejection_reason.")
        return self


class JsonlDecisionJournal:
    """Append-only local JSONL journal for offline CLI usage and audit trails."""

    def __init__(self, path: Path | str = Path("data/imports/decision_logs.jsonl")) -> None:
        self.path = Path(path)

    def append(self, entry: DecisionLog) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(entry.model_dump_json() + "\n")

    def list_all(self) -> list[DecisionLog]:
        if not self.path.exists():
            return []
        entries: list[DecisionLog] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped:
                entries.append(DecisionLog.model_validate_json(stripped))
        return entries
