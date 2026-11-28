"""Investment Constitution (IPS) schema, loader, and governance validators."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import AliasChoices, BaseModel, Field, model_validator


class ParameterStatus(StrEnum):
    """Lifecycle status for an IPS configurable parameter."""

    CONFIRMED = "CONFIRMED"
    PENDING_CONFIRMATION = "PENDING_CONFIRMATION"


class ConfigurableParameter(BaseModel):
    """A single IPS parameter that may be confirmed or pending user confirmation."""

    value: Any = None
    status: ParameterStatus = ParameterStatus.PENDING_CONFIRMATION
    blocking: bool = False
    unit: str = ""
    description: str = ""

    @model_validator(mode="after")
    def _validate_pending_cannot_block(self) -> ConfigurableParameter:
        if self.status == ParameterStatus.PENDING_CONFIRMATION and self.blocking:
            raise ValueError(
                "Parameters in PENDING_CONFIRMATION status must have blocking=False per PRD §1.3."
            )
        if self.status == ParameterStatus.CONFIRMED and self.value is None:
            raise ValueError("CONFIRMED parameters must have a non-null value.")
        return self


class PriorityItem(BaseModel):
    """Ranked investment priority from PRD §1.2."""

    rank: int = Field(ge=1)
    name: str
    description: str


class ConfirmedBaseline(BaseModel):
    """User-confirmed V1.0 baseline settings."""

    brokers: list[str] = Field(min_length=1)
    active_brokers: list[str] = Field(default_factory=list)
    portfolio_scale_usd: Decimal = Field(gt=Decimal("0"))
    active_portfolio_scale_usd: Decimal | None = Field(default=None, gt=Decimal("0"))
    risk_profile: str
    alpha_budget_policy: str
    interaction_mode: str
    delivery_channel: str
    data_sources: dict[str, str]
    storage: dict[str, str]
    priorities: list[PriorityItem] = Field(min_length=1)

    @model_validator(mode="after")
    def _default_active_brokers(self) -> ConfirmedBaseline:
        if not self.active_brokers:
            self.active_brokers = list(self.brokers)
        return self


class HardProhibitions(BaseModel):
    """Non-negotiable safety guardrails enforced across all workflows."""

    no_auto_trading: bool = True
    no_broker_password_storage: bool = True
    no_unauthorized_scraping: bool = True
    block_recommendations_on_dq_failure: bool = True


class InvestmentConstitution(BaseModel):
    """Validated Investment Constitution (IPS) configuration."""

    version: str
    updated_at: str | None = None
    execution_mode: str
    confirmed_baseline: ConfirmedBaseline
    parameters: dict[str, ConfigurableParameter] = Field(
        validation_alias=AliasChoices("parameters", "pending_parameters")
    )
    hard_prohibitions: HardProhibitions
    revision_history: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def pending_parameters(self) -> dict[str, ConfigurableParameter]:
        """Backward-compatible alias for ``parameters``."""
        return self.parameters

    @model_validator(mode="after")
    def _validate_safety_invariants(self) -> InvestmentConstitution:
        if self.execution_mode != "RECOMMEND_ONLY":
            raise ValueError(
                f"Invalid execution_mode '{self.execution_mode}': V1 requires 'RECOMMEND_ONLY'."
            )
        if not self.hard_prohibitions.no_auto_trading:
            raise ValueError("hard_prohibitions.no_auto_trading must be True.")
        if not self.hard_prohibitions.no_broker_password_storage:
            raise ValueError("hard_prohibitions.no_broker_password_storage must be True.")
        if not self.hard_prohibitions.no_unauthorized_scraping:
            raise ValueError("hard_prohibitions.no_unauthorized_scraping must be True.")
        if not self.hard_prohibitions.block_recommendations_on_dq_failure:
            raise ValueError("hard_prohibitions.block_recommendations_on_dq_failure must be True.")
        return self

    def is_rule_enforced(self, name: str) -> bool:
        """Return True only when the parameter exists, is CONFIRMED, and has a value."""
        param = self.parameters.get(name)
        if param is None:
            return False
        return param.status == ParameterStatus.CONFIRMED and param.value is not None

    def is_blocking_rule(self, name: str) -> bool:
        """Return True when the rule is confirmed, non-null, and configured as blocking."""
        param = self.parameters.get(name)
        if param is None:
            return False
        return (
            param.status == ParameterStatus.CONFIRMED and param.value is not None and param.blocking
        )

    def get_parameter_decimal(self, name: str) -> Decimal | None:
        """Return confirmed numeric parameter as Decimal, or None if unconfirmed."""
        if not self.is_rule_enforced(name):
            return None
        raw = self.parameters[name].value
        try:
            return Decimal(str(raw))
        except InvalidOperation as exc:
            raise ValueError(f"Parameter '{name}' value {raw!r} is not numeric.") from exc

    def pending_parameter_names(self) -> list[str]:
        """Return parameter names still awaiting user confirmation."""
        return [
            name
            for name, param in self.parameters.items()
            if param.status == ParameterStatus.PENDING_CONFIRMATION
        ]

    def update_parameter(
        self,
        name: str,
        value: Any,
        *,
        status: ParameterStatus = ParameterStatus.CONFIRMED,
        blocking: bool | None = None,
        reason: str = "",
    ) -> ConfigurableParameter:
        """Update an existing IPS parameter (or create a new one) with revision audit."""
        existing = self.parameters.get(name)
        old_value = existing.value if existing else None
        new_blocking = existing.blocking if (existing and blocking is None) else bool(blocking)
        if status == ParameterStatus.PENDING_CONFIRMATION:
            new_blocking = False

        updated = ConfigurableParameter(
            value=value,
            status=status,
            blocking=new_blocking,
            unit=existing.unit if existing else "",
            description=existing.description if existing else "",
        )
        self.parameters[name] = updated

        now_iso = datetime.now(UTC).isoformat()
        self.updated_at = now_iso
        self.revision_history.append(
            {
                "updated_at": now_iso,
                "parameter": name,
                "old_value": old_value,
                "new_value": value,
                "status": status.value,
                "blocking": new_blocking,
                "reason": reason or f"Updated {name}",
            }
        )
        return updated


def load_constitution(
    path: Path | str = Path("config/investment_constitution.yaml"),
) -> InvestmentConstitution:
    """Load and validate an Investment Constitution YAML file."""
    file_path = Path(path)
    raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected mapping in constitution file: {file_path}")
    return InvestmentConstitution.model_validate(raw)


def save_constitution(
    constitution: InvestmentConstitution,
    path: Path | str = Path("config/investment_constitution.yaml"),
) -> None:
    """Persist a validated InvestmentConstitution back to YAML cleanly."""
    file_path = Path(path)
    payload = constitution.model_dump(mode="json")
    # Serialize Decimal fields cleanly as numbers when integer/plain float-compatible strings
    for key in ("portfolio_scale_usd", "active_portfolio_scale_usd"):
        val = payload["confirmed_baseline"].get(key)
        if val is not None:
            dec = Decimal(str(val))
            payload["confirmed_baseline"][key] = (
                int(dec) if dec == dec.to_integral_value() else str(dec)
            )

    file_path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
