"""Tests for PRD v1.6 pure-deficit DCA routing, 5/25 rebalancing, and 52W drawdown SGOV shield."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from investment_agent.cli import main
from investment_agent.config.constitution import load_constitution
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
from investment_agent.strategy import (
    BenchmarkDrawdownSnapshot,
    ShieldRegime,
    SleeveDriftStatus,
    check_rebalance_5_25,
    evaluate_shield_deployment,
    route_monthly_dca,
)


def _build_strategy_snapshot(
    *,
    voo_val: Decimal = Decimal("20000"),
    qqqm_val: Decimal = Decimal("10000"),
    cgdv_val: Decimal = Decimal("15000"),
    vxus_val: Decimal = Decimal("0"),
    sgov_val: Decimal = Decimal("5000"),
    nvda_val: Decimal = Decimal("45000"),
    tqqq_val: Decimal = Decimal("5000"),
    cash_val: Decimal = Decimal("0"),
):
    as_of = datetime(2026, 11, 27, 16, 0, tzinfo=UTC)
    acct = Account(
        account_id="robinhood_taxable",
        broker="robinhood",
        account_name="Robinhood Taxable",
        account_type=AccountType.TAXABLE,
    )
    items = [
        ("VOO", AssetType.ETF, voo_val, Decimal("500")),
        ("QQQM", AssetType.ETF, qqqm_val, Decimal("200")),
        ("CGDV", AssetType.ETF, cgdv_val, Decimal("50")),
        ("VXUS", AssetType.ETF, vxus_val, Decimal("60")),
        ("SGOV", AssetType.ETF, sgov_val, Decimal("100")),
        ("NVDA", AssetType.EQUITY, nvda_val, Decimal("150")),
        ("TQQQ", AssetType.ETF, tqqq_val, Decimal("50")),
    ]
    positions: list[Position] = []
    prices: list[MarketPrice] = []
    for sym, atype, val, px in items:
        if val <= 0:
            continue
        positions.append(
            Position(
                account_id="robinhood_taxable",
                broker="robinhood",
                symbol=sym,
                asset_type=atype,
                quantity=(val / px),
                cost_basis=val,
                market_price=px,
                market_value=val,
                as_of=as_of,
                source="test",
            )
        )
        prices.append(
            MarketPrice(
                symbol=sym,
                price_date=date(2026, 11, 27),
                close_price=px,
                currency="USD",
                source="test",
            )
        )
    cash = CashBalance(
        account_id="robinhood_taxable",
        broker="robinhood",
        amount=cash_val,
        as_of=as_of,
        source="test",
    )
    return build_portfolio_snapshot(
        accounts=[acct],
        positions=positions,
        cash_balances=[cash],
        market_prices=prices,
        reference_date=date(2026, 11, 27),
    )


def test_pure_deficit_dca_routing_and_rebalance_5_25() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _build_strategy_snapshot()

    plan = route_monthly_dca(snap, constitution, amount_usd=Decimal("1300"))
    assert plan.active_preset == "aggressive_compounder_80_5_15"
    assert sum((ln.allocated_usd for ln in plan.lines), Decimal("0")) == Decimal("1300.00")
    # CGDV counts as SCHD proxy (15% == 15% target), so SCHD gets $0; SATELLITE never gets DCA
    routed_syms = {ln.symbol for ln in plan.lines}
    assert "SCHD" not in routed_syms
    assert "SATELLITE" not in routed_syms
    assert {"VOO", "QQQM", "VXUS"}.issubset(routed_syms)

    reb = check_rebalance_5_25(snap, constitution)
    assert reb.needs_rebalance is True
    assert "TQQQ" in reb.prohibited_holdings
    by_sleeve = {s.sleeve: s for s in reb.sleeves}
    assert by_sleeve["SCHD"].status == SleeveDriftStatus.ON_TARGET
    assert by_sleeve["SATELLITE"].status == SleeveDriftStatus.OVERWEIGHT_BREACH


def test_52w_drawdown_shield_ladder_15_20_25_and_operational_floor() -> None:
    constitution = load_constitution("config/investment_constitution.yaml")
    snap = _build_strategy_snapshot(sgov_val=Decimal("5000"))  # 5% of $100k -> $4,500 deployable

    # -10% routine pullback must NOT trigger deployment
    b10 = BenchmarkDrawdownSnapshot(
        as_of=snap.as_of,
        benchmark_symbol="VOO",
        current_price=Decimal("450"),
        high_52w=Decimal("500"),
        drawdown_52w_pct=Decimal("-10.00"),
    )
    p10 = evaluate_shield_deployment(snap, constitution, b10)
    assert p10.regime == ShieldRegime.NORMAL_HOLD
    assert p10.is_actionable_deployment is False
    assert p10.recommended_deploy_usd == Decimal("0.00")

    # -15% -> T1 (33% of $4,500 = $1,485)
    b15 = b10.model_copy(update={"drawdown_52w_pct": Decimal("-15.00")})
    p15 = evaluate_shield_deployment(snap, constitution, b15)
    assert p15.regime == ShieldRegime.DEPLOY_T1
    assert p15.is_actionable_deployment is True
    assert p15.recommended_deploy_usd == Decimal("1485.00")

    # -20% -> T2 (66% of $4,500 = $2,970)
    b20 = b10.model_copy(update={"drawdown_52w_pct": Decimal("-20.00")})
    p20 = evaluate_shield_deployment(snap, constitution, b20)
    assert p20.regime == ShieldRegime.DEPLOY_T2
    assert p20.recommended_deploy_usd == Decimal("2970.00")

    # -25% -> T3 (100% of $4,500 = $4,500, preserving 0.5% = $500 operational floor)
    b25 = b10.model_copy(update={"drawdown_52w_pct": Decimal("-25.00")})
    p25 = evaluate_shield_deployment(snap, constitution, b25)
    assert p25.regime == ShieldRegime.DEPLOY_T3
    assert p25.recommended_deploy_usd == Decimal("4500.00")
    routed_total = sum((ln.allocated_usd for ln in p25.deployment_lines), Decimal("0"))
    assert routed_total == Decimal("4500.00")


def test_cli_route_dca_and_macro_shield_offline(capsys, tmp_path: Path) -> None:
    cfg = tmp_path / "constitution.yaml"
    cfg.write_text(Path("config/investment_constitution.yaml").read_text(encoding="utf-8"))

    rc_dca = main(
        ["route-dca", "--config", str(cfg), "--source", "csv", "--offline", "--format", "json"]
    )
    assert rc_dca == 0
    dca_out = json.loads(capsys.readouterr().out)
    assert dca_out["active_preset"] == "aggressive_compounder_80_5_15"

    rc_sh = main(
        ["macro-shield", "--config", str(cfg), "--source", "csv", "--offline", "--format", "json"]
    )
    assert rc_sh == 0
    sh_out = json.loads(capsys.readouterr().out)
    assert sh_out["regime"] in {r.value for r in ShieldRegime}
