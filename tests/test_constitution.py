"""Tests for Investment Constitution v1.0 loading, updates, and governance rules."""

from decimal import Decimal
from pathlib import Path

import pytest

from investment_agent.config.constitution import (
    ConfigurableParameter,
    InvestmentConstitution,
    ParameterStatus,
    load_constitution,
    save_constitution,
)


def test_load_repo_constitution_v1_confirmed_values() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    assert constitution.version == "1.2"
    assert constitution.execution_mode == "RECOMMEND_ONLY"
    assert constitution.confirmed_baseline.brokers == ["fidelity", "robinhood", "schwab"]
    assert constitution.confirmed_baseline.active_brokers == ["robinhood", "fidelity", "schwab"]
    assert constitution.confirmed_baseline.non_decision_brokers == ["schwab"]
    assert constitution.confirmed_baseline.active_portfolio_scale_usd == Decimal("110000")
    assert constitution.hard_prohibitions.no_auto_trading is True
    assert constitution.pending_parameter_names() == []

    assert constitution.get_parameter_decimal("dca_amount_usd") == Decimal("1300")
    assert constitution.parameters["dca_frequency"].value == "monthly"
    assert constitution.get_parameter_decimal("emergency_cash_min_usd") == Decimal("0")
    assert constitution.get_parameter_decimal("tax_reserve_min_usd") == Decimal("0")
    assert constitution.get_parameter_decimal("investable_cash_min_pct") == Decimal("5")
    assert constitution.get_parameter_decimal("max_single_stock_pct") == Decimal("15")
    assert constitution.get_parameter_decimal("max_sector_pct") == Decimal("50")
    assert constitution.get_parameter_decimal("drawdown_review_threshold_pct") == Decimal("10")
    assert constitution.parameters["account_tax_types"].value == {
        "fidelity_taxable": "taxable",
        "fidelity_roth_ira": "roth_ira",
        "robinhood_taxable": "taxable",
    }
    assert constitution.allocation_strategy is not None
    shield = constitution.allocation_strategy.shield_deployment
    assert shield.enabled is True
    assert shield.t1_drawdown_pct == Decimal("-15")
    assert shield.t2_drawdown_pct == Decimal("-20")
    assert shield.t3_drawdown_pct == Decimal("-25")
    assert shield.min_operational_floor_pct == Decimal("0.5")
    assert shield.deployment_routing == "core_etf_routing"


def test_pending_parameter_cannot_be_blocking() -> None:
    with pytest.raises(ValueError, match="PENDING_CONFIRMATION"):
        ConfigurableParameter(
            value=None,
            status=ParameterStatus.PENDING_CONFIRMATION,
            blocking=True,
        )


def test_update_parameter_and_save_roundtrip(tmp_path: Path) -> None:
    src = Path("config/investment_constitution.yaml")
    dst = tmp_path / "constitution.yaml"
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    constitution = load_constitution(dst)
    constitution.update_parameter("dca_amount_usd", 1800, reason="User raise")
    save_constitution(constitution, dst)

    reloaded = load_constitution(dst)
    assert reloaded.get_parameter_decimal("dca_amount_usd") == Decimal("1800")
    assert len(reloaded.revision_history) >= 2
    assert reloaded.revision_history[-1]["parameter"] == "dca_amount_usd"


def test_non_recommend_only_mode_rejected() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    data = constitution.model_dump()
    data["execution_mode"] = "AUTO_TRADE"
    with pytest.raises(ValueError, match="RECOMMEND_ONLY"):
        InvestmentConstitution.model_validate(data)
