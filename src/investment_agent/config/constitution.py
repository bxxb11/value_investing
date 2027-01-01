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
    non_decision_brokers: list[str] = Field(default_factory=lambda: ["schwab"])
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


class SleeveRole(StrEnum):
    """Strategic role of an allocation sleeve in Step A."""

    CORE_ETF = "core_etf"
    SHIELD = "shield"
    SATELLITE = "satellite"


class SleeveTarget(BaseModel):
    """Target weight and routing metadata for a single ETF or strategic bucket."""

    target_pct: Decimal = Field(ge=Decimal("0"), le=Decimal("100"))
    role: SleeveRole = SleeveRole.CORE_ETF
    proxy_symbols: list[str] = Field(default_factory=list)
    dca_eligible: bool = True
    description: str = ""


class AllocationPreset(BaseModel):
    """Named strategic asset allocation preset."""

    description: str = ""
    sleeves: dict[str, SleeveTarget] = Field(min_length=1)


class ShieldDeploymentConfig(BaseModel):
    """ATH drawdown SGOV ladder with target-cap anchoring and HY OAS soft brake."""

    enabled: bool = True
    benchmark_symbol: str = "VOO"
    t1_drawdown_pct: Decimal = Field(default=Decimal("-15"), lt=Decimal("0"))
    t1_target_shield_pct: Decimal = Field(
        default=Decimal("3.5"), ge=Decimal("0"), le=Decimal("100")
    )
    t2_drawdown_pct: Decimal = Field(default=Decimal("-20"), lt=Decimal("0"))
    t2_target_shield_pct: Decimal = Field(
        default=Decimal("2.0"), ge=Decimal("0"), le=Decimal("100")
    )
    t3_drawdown_pct: Decimal = Field(default=Decimal("-25"), lt=Decimal("0"))
    t3_target_shield_pct: Decimal = Field(
        default=Decimal("0.5"), ge=Decimal("0"), le=Decimal("100")
    )
    min_operational_floor_pct: Decimal = Field(
        default=Decimal("0.5"), ge=Decimal("0"), lt=Decimal("5")
    )
    refill_drawdown_min_pct: Decimal = Field(default=Decimal("-5"), le=Decimal("0"))
    hy_oas_warning_pct: Decimal = Field(default=Decimal("6.5"), gt=Decimal("0"))
    deployment_routing: str = "core_etf_routing"


class AllocationStrategyConfig(BaseModel):
    """Flexible Step A allocation strategy with presets, custom overrides, and guardrails."""

    active_preset: str = "aggressive_compounder_80_5_15"
    presets: dict[str, AllocationPreset] = Field(min_length=1)
    custom_overrides: dict[str, Decimal] = Field(default_factory=dict)
    prohibited_symbols: list[str] = Field(default_factory=list)
    min_dca_ticket_usd: Decimal = Field(default=Decimal("150"), ge=Decimal("0"))
    rebalance_abs_band_pct: Decimal = Field(default=Decimal("5"), gt=Decimal("0"))
    rebalance_rel_band_pct: Decimal = Field(default=Decimal("25"), gt=Decimal("0"))
    shield_deployment: ShieldDeploymentConfig = Field(default_factory=ShieldDeploymentConfig)

    def resolved_sleeves(self) -> dict[str, SleeveTarget]:
        """Return active preset sleeves with custom_overrides applied."""
        if self.active_preset not in self.presets:
            raise ValueError(
                f"Unknown active_preset '{self.active_preset}'. "
                f"Available: {sorted(self.presets.keys())}"
            )
        base = self.presets[self.active_preset].sleeves
        resolved: dict[str, SleeveTarget] = {}
        for sym, sleeve in base.items():
            key = sym.upper()
            resolved[key] = sleeve.model_copy(
                update={"proxy_symbols": [p.upper() for p in sleeve.proxy_symbols]}
            )
        for raw_sym, override_pct in self.custom_overrides.items():
            sym = raw_sym.upper()
            if override_pct < Decimal("0") or override_pct > Decimal("100"):
                raise ValueError(
                    f"Override weight for {sym} must be in [0, 100], got {override_pct}"
                )
            if sym in resolved:
                resolved[sym] = resolved[sym].model_copy(update={"target_pct": override_pct})
            else:
                role = SleeveRole.SATELLITE if sym == "SATELLITE" else SleeveRole.CORE_ETF
                resolved[sym] = SleeveTarget(
                    target_pct=override_pct,
                    role=role,
                    dca_eligible=(role != SleeveRole.SATELLITE),
                )
        total = sum((s.target_pct for s in resolved.values()), Decimal("0"))
        if abs(total - Decimal("100")) > Decimal("0.01"):
            raise ValueError(
                f"Resolved allocation weights for preset '{self.active_preset}' "
                f"must sum to 100%, got {total}%."
            )
        return resolved

    def prohibited_set(self) -> set[str]:
        """Return uppercase set of zero-allocation prohibited symbols."""
        return {s.strip().upper() for s in self.prohibited_symbols if s.strip()}


class EngineCalibrationConfig(BaseModel):
    """Minimalist calibration thresholds for deterministic engines (PRD v1.6–v1.8)."""

    max_dossier_age_days: int = Field(default=120, ge=1, le=365)
    max_override_ttl_days: int = Field(default=180, ge=1, le=365)
    winner_soft_cap_pct: Decimal = Field(default=Decimal("25"), ge=Decimal("15"), le=Decimal("50"))
    satellite_initial_target_min_pct: Decimal = Field(default=Decimal("5"), gt=Decimal("0"))
    satellite_initial_target_max_pct: Decimal = Field(default=Decimal("7"), gt=Decimal("0"))
    starter_min_5y_irr_pct: Decimal = Field(default=Decimal("10"), ge=Decimal("0"))
    trim_max_5y_irr_spread_over_rf_pct: Decimal = Field(default=Decimal("2"), ge=Decimal("0"))
    default_risk_free_rate_pct: Decimal = Field(default=Decimal("4.25"), ge=Decimal("0"))
    tax_switch_horizon_years: int = Field(default=3, ge=1, le=10)


class TaxProfileConfig(BaseModel):
    """Tax-loss harvesting and YTD realized gain/loss estimation parameters."""

    enabled: bool = True
    broker_scope: list[str] = Field(default_factory=lambda: ["robinhood"])
    short_term_tax_rate_pct: Decimal = Field(
        default=Decimal("46.0"), ge=Decimal("0"), le=Decimal("60")
    )
    long_term_tax_rate_pct: Decimal = Field(
        default=Decimal("33.0"), ge=Decimal("0"), le=Decimal("50")
    )
    annual_ordinary_loss_deduction_usd: Decimal = Field(default=Decimal("3000"), ge=Decimal("0"))
    prior_year_loss_carryforward_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    min_harvest_loss_usd: Decimal = Field(default=Decimal("100"), ge=Decimal("0"))
    lt_approaching_window_days: int = Field(default=60, ge=1, le=180)
    year_end_countdown_days: int = Field(default=60, ge=1, le=120)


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
    allocation_strategy: AllocationStrategyConfig | None = None
    engine_calibration: EngineCalibrationConfig = Field(default_factory=EngineCalibrationConfig)
    tax_profile: TaxProfileConfig = Field(default_factory=TaxProfileConfig)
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
        if self.allocation_strategy is not None:
            sleeves = self.allocation_strategy.resolved_sleeves()
            cash_min = self.get_parameter_decimal("investable_cash_min_pct")
            if cash_min is not None:
                shield_total = sum(
                    (s.target_pct for s in sleeves.values() if s.role == SleeveRole.SHIELD),
                    Decimal("0"),
                )
                if shield_total < cash_min:
                    raise ValueError(
                        f"Allocation shield sleeves sum ({shield_total}%) is below "
                        f"IPS investable_cash_min_pct ({cash_min}%)."
                    )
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
