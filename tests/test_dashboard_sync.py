"""Tests for Google Sheets dashboard sync payload, webhook push, email CTA, and CLI."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from investment_agent.briefing.dashboard_sync import (
    DashboardWebhookConfig,
    build_dashboard_payload,
    push_dashboard_to_sheets,
)
from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.cli import main as cli_main
from investment_agent.config.constitution import load_constitution
from investment_agent.knowledge.models import DossierSummary
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    CashBucket,
    MarketPrice,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.portfolio.snapshot import build_portfolio_snapshot, split_401k_from_snapshot
from investment_agent.strategy import (
    BenchmarkDrawdownSnapshot,
    IndexValuationSnapshot,
    check_rebalance_5_25,
    route_monthly_dca,
)


def _sample_multi_broker_snapshot(*, as_of: datetime | None = None, stale_basis: bool = False):
    ts = as_of or datetime(2026, 12, 20, 21, 0, tzinfo=UTC)
    basis_ts = datetime(2026, 10, 1, 16, 0, tzinfo=UTC) if stale_basis else ts
    accounts = [
        Account(
            account_id="robinhood_IND-1",
            broker=Broker.ROBINHOOD,
            account_name="Robinhood Taxable",
            account_type=AccountType.TAXABLE,
        ),
        Account(
            account_id="fidelity_ROTH-1",
            broker=Broker.FIDELITY,
            account_name="Fidelity Roth IRA",
            account_type=AccountType.ROTH_IRA,
        ),
        Account(
            account_id="fidelity_401K-1",
            broker=Broker.FIDELITY,
            account_name="Employer 401(k) Plan",
            account_type=AccountType.TRADITIONAL_IRA,
        ),
    ]
    positions = [
        Position(
            account_id="robinhood_IND-1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="VOO",
            asset_type=AssetType.ETF,
            quantity=Decimal("100"),
            average_cost=Decimal("450"),
            market_price=Decimal("520"),
            market_value=Decimal("52000"),
            as_of=basis_ts,
            source="test",
        ),
        Position(
            account_id="robinhood_IND-1",
            broker=Broker.ROBINHOOD,
            account_type=AccountType.TAXABLE,
            symbol="TQQQ",
            asset_type=AssetType.ETF,
            quantity=Decimal("10"),
            average_cost=Decimal("60"),
            market_price=Decimal("70"),
            market_value=Decimal("700"),
            as_of=basis_ts,
            source="test",
        ),
        Position(
            account_id="fidelity_ROTH-1",
            broker=Broker.FIDELITY,
            account_type=AccountType.ROTH_IRA,
            symbol="MCD",
            asset_type=AssetType.EQUITY,
            quantity=Decimal("40"),
            average_cost=Decimal("260"),
            market_price=Decimal("250"),
            market_value=Decimal("10000"),
            as_of=basis_ts,
            source="test",
        ),
        Position(
            account_id="fidelity_401K-1",
            broker=Broker.FIDELITY,
            account_type=AccountType.TRADITIONAL_IRA,
            symbol="FXAIX",
            asset_type=AssetType.MUTUAL_FUND,
            quantity=Decimal("100"),
            average_cost=None,
            market_price=Decimal("200"),
            market_value=Decimal("20000"),
            as_of=basis_ts,
            source="test",
        ),
    ]
    cash = [
        CashBalance(
            account_id="robinhood_IND-1",
            broker=Broker.ROBINHOOD,
            bucket=CashBucket.INVESTABLE_CASH,
            symbol="CASH",
            amount=Decimal("7300"),
            as_of=basis_ts,
            source="test",
        )
    ]
    prices = [
        MarketPrice(
            symbol=p.symbol,
            price_date=ts.date(),
            close_price=p.market_price,  # type: ignore[arg-type]
            source="test",
        )
        for p in positions
        if p.market_price is not None
    ]
    snap = build_portfolio_snapshot(
        accounts=accounts,
        positions=positions,
        cash_balances=cash,
        market_prices=prices,
        as_of=ts,
        reference_date=ts.date(),
    )
    return snap


def test_build_dashboard_payload_ratios_history_holdings_and_blocks() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _sample_multi_broker_snapshot()
    tradable_snap, k401_nlv = split_401k_from_snapshot(snap)
    assert k401_nlv == Decimal("20000.0000")

    bench = BenchmarkDrawdownSnapshot(
        as_of=snap.as_of,
        benchmark_symbol="VOO",
        current_price=Decimal("520.00"),
        ath_price=Decimal("540.00"),
        drawdown_ath_pct=Decimal("-3.70"),
        hy_oas_pct=Decimal("3.40"),
        hy_oas_date="2026-12-19",
        source="test",
    )
    dca_plan = route_monthly_dca(tradable_snap, constitution, benchmark=bench)
    rebalance = check_rebalance_5_25(tradable_snap, constitution)
    pdi_result = evaluate_portfolio_decisions(
        tradable_snap,
        constitution,
        dossiers={
            "MCD": DossierSummary(
                symbol="MCD",
                status="healthy",
                percentile_confidence="HIGH",
                buy_zone_price=Decimal("260"),
                last_reviewed=date(2026, 12, 10),
            )
        },
    )
    index_vals = [
        IndexValuationSnapshot(
            index_code="SP500",
            etf_symbol="VOO",
            name="标普500",
            pe_ttm=Decimal("26.50"),
            pe_percentile_pct=Decimal("82.5"),
            pb=Decimal("4.80"),
            pb_percentile_pct=Decimal("91.0"),
            as_of_date="2026-12-19",
        ),
        IndexValuationSnapshot(
            index_code="NDX",
            etf_symbol="QQQM",
            name="纳指100",
            pe_ttm=Decimal("31.20"),
            pe_percentile_pct=Decimal("65.0"),
            as_of_date="2026-12-19",
        ),
    ]
    history_rows = [
        {
            "as_of": "2026-12-10T16:00:00+00:00",
            "net_liquidation_value": "95000",
            "invested_value": "88000",
            "total_cash": "7000",
        },
        {
            "as_of": "2026-12-10T22:00:00+00:00",
            "net_liquidation_value": "96000",
            "invested_value": "89000",
            "total_cash": "7000",
        },
        {
            "as_of": "2026-12-15T20:00:00+00:00",
            "net_liquidation_value": "86400",
            "invested_value": "79400",
            "total_cash": "7000",
        },
    ]

    payload = build_dashboard_payload(
        snap,
        pdi_result,
        constitution,
        dca_plan=dca_plan,
        rebalance_report=rebalance,
        previous_nlv=Decimal("86400"),
        previous_as_of=datetime(2026, 12, 15, 20, 0, tzinfo=UTC),
        history_rows=history_rows,
        decision_snapshot=tradable_snap,
        index_valuations=index_vals,
    )

    ov = {row[0]: row[1] for row in payload.overview[1:]}
    assert ov["total_nlv_usd"] == 90000.0
    assert ov["tradable_nlv_usd"] == 70000.0
    assert ov["k401_nlv_usd"] == 20000.0
    # Percentages are stored as decimal ratios
    assert ov["benchmark_drawdown_ath_pct"] == pytest.approx(-0.037, abs=1e-6)
    assert ov["hy_oas_pct"] == pytest.approx(0.034, abs=1e-6)
    assert ov["sp500_pe_pct"] == pytest.approx(0.825, abs=1e-6)
    assert ov["sp500_zone"] == "偏高"
    assert ov["ndx_zone"] == "适中"
    assert ov["goal_target_usd"] == 2000000.0
    assert ov["goal_step_up_pct"] == 0.08
    assert ov["goal_baseline_return_pct"] == 0.075
    assert ov["status_level"] == "ATTENTION"  # MCD is GREEN_BUY_ZONE and in Top 5

    # History_NLV deduplicated by date, sorted ascending, peak & drawdown computed
    assert len(payload.history_nlv_rows) == 3
    assert [r[0] for r in payload.history_nlv_rows] == ["2026-12-10", "2026-12-15", "2026-12-20"]
    assert payload.history_nlv_rows[0][1] == 96000.0  # latest snapshot on 12-10 wins
    assert payload.history_nlv_rows[1][5] == 96000.0  # peak
    assert payload.history_nlv_rows[1][6] == pytest.approx(-0.10, abs=1e-6)  # drawdown
    assert payload.history_nlv_rows[2][9] == "daily_mtm"
    assert payload.history_nlv_rows[2][2] == 70000.0  # tradable NLV

    # Accounts sorted desc by NLV with 401(k) marked excluded
    assert payload.accounts[0][:2] == ["账户名称", "总净值"]
    assert payload.accounts[1][0] == "Robinhood Taxable"
    k401_row = next(r for r in payload.accounts[1:] if "401(k)" in r[0])
    assert k401_row[8] == "仅概览(排除)"

    # Holdings contain all 4 positions (no truncation), role, gate signal, and prohibited flag
    assert len(payload.holdings) == 5
    h_by_sym = {r[0]: r for r in payload.holdings[1:]}
    assert h_by_sym["MCD"][13] == "GREEN_BUY_ZONE"
    assert h_by_sym["TQQQ"][1] == "禁止资产"
    assert h_by_sym["TQQQ"][16] == "是"
    assert h_by_sym["FXAIX"][1] == "401(k) 概览"

    # Strategy_Signals blocks
    assert len(payload.strategy_blocks["bucket_summary"]) == 5  # header + 4 buckets
    assert len(payload.strategy_blocks["sleeve_dca"]) >= 2
    assert len(payload.strategy_blocks["index_valuations"]) == 3
    assert len(payload.strategy_blocks["shield_ladder"]) == 5
    assert any(r[0] == "P1风控" for r in payload.strategy_blocks["alerts_and_triggers"][1:])


def test_build_dashboard_payload_status_levels_shield_observation_and_p0() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))

    # 1. SHIELD_DEPLOY
    snap = _sample_multi_broker_snapshot()
    tradable_snap, _ = split_401k_from_snapshot(snap)
    crash_bench = BenchmarkDrawdownSnapshot(
        as_of=snap.as_of,
        benchmark_symbol="VOO",
        current_price=Decimal("450.00"),
        ath_price=Decimal("540.00"),
        drawdown_ath_pct=Decimal("-16.67"),
        hy_oas_pct=Decimal("7.10"),
        source="test",
    )
    dca_crash = route_monthly_dca(tradable_snap, constitution, benchmark=crash_bench)
    pdi_ok = evaluate_portfolio_decisions(tradable_snap, constitution)
    payload_shield = build_dashboard_payload(
        snap, pdi_ok, constitution, dca_plan=dca_crash, decision_snapshot=tradable_snap
    )
    ov_shield = {r[0]: r[1] for r in payload_shield.overview[1:]}
    assert ov_shield["status_level"] == "SHIELD_DEPLOY"
    assert ov_shield["credit_risk_warning"] is True

    # 2. OBSERVATION (>30d stale broker snapshot)
    stale_snap = _sample_multi_broker_snapshot(stale_basis=True)
    stale_tradable, _ = split_401k_from_snapshot(stale_snap)
    pdi_stale = evaluate_portfolio_decisions(stale_tradable, constitution)
    payload_obs = build_dashboard_payload(
        stale_snap, pdi_stale, constitution, decision_snapshot=stale_tradable
    )
    ov_obs = {r[0]: r[1] for r in payload_obs.overview[1:]}
    assert ov_obs["status_level"] == "OBSERVATION"
    assert all(
        r[13] == "观察暂停" for r in payload_obs.holdings[1:] if r[1] != "401(k) 概览"
    )

    # 3. P0_BLOCKED
    pdi_blocked = pdi_ok.model_copy(
        update={"blocked_by_dq": True, "dq_block_reasons": ["STALE_PRICE: VOO"]}
    )
    payload_p0 = build_dashboard_payload(
        snap, pdi_blocked, constitution, decision_snapshot=tradable_snap
    )
    ov_p0 = {r[0]: r[1] for r in payload_p0.overview[1:]}
    assert ov_p0["status_level"] == "P0_BLOCKED"


def test_push_dashboard_to_sheets_follows_302_and_hides_secrets() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _sample_multi_broker_snapshot()
    tradable_snap, _ = split_401k_from_snapshot(snap)
    pdi_ok = evaluate_portfolio_decisions(tradable_snap, constitution)
    payload = build_dashboard_payload(snap, pdi_ok, constitution, decision_snapshot=tradable_snap)

    # dry_run skips network
    assert push_dashboard_to_sheets(payload, DashboardWebhookConfig(), dry_run=True) == {
        "pushed": False,
        "dry_run": True,
    }

    # Missing config raises ValueError
    with pytest.raises(ValueError, match="GSHEETS_WEBHOOK_URL"):
        push_dashboard_to_sheets(payload, DashboardWebhookConfig(), dry_run=False)

    secret = "super-secret-token-xyz-123"
    webhook_url = "https://script.google.com/macros/s/fake-id/exec"
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == webhook_url:
            seen["method"] = request.method
            seen["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                302,
                headers={"Location": "https://script.googleusercontent.com/macros/echo?user=1"},
            )
        return httpx.Response(
            200,
            json={
                "ok": True,
                "updated_tabs": ["Overview", "Holdings"],
                "history_rows_total": 12,
            },
        )

    cfg = DashboardWebhookConfig(webhook_url=webhook_url, webhook_secret=secret)
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        res = push_dashboard_to_sheets(payload, cfg, client=client)

    assert seen["method"] == "POST"
    assert seen["body"]["secret"] == secret  # type: ignore[index]
    assert seen["body"]["payload"]["as_of_date"] == "2026-12-20"  # type: ignore[index]
    assert res == {
        "pushed": True,
        "dry_run": False,
        "updated_tabs": ["Overview", "Holdings"],
        "history_rows_total": 12,
    }

    # Error response must not leak secret or webhook_url
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ok": False, "error": f"bad {secret} at {webhook_url}"},
        )

    with (
        httpx.Client(transport=httpx.MockTransport(fail_handler), follow_redirects=True) as client,
        pytest.raises(RuntimeError) as exc_info,
    ):
        push_dashboard_to_sheets(payload, cfg, client=client)

    assert secret not in str(exc_info.value)
    assert webhook_url not in str(exc_info.value)


def test_daily_briefing_dashboard_cta_button_and_sanitization() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _sample_multi_broker_snapshot()
    tradable_snap, _ = split_401k_from_snapshot(snap)
    pdi_ok = evaluate_portfolio_decisions(tradable_snap, constitution)

    sheet_url = "https://docs.google.com/spreadsheets/d/abc123/edit"
    doc_with = generate_daily_briefing(
        snap, pdi_ok, constitution, decision_snapshot=tradable_snap, dashboard_url=sheet_url
    )
    assert "打开实时 Google Sheets 看板" in doc_with.html_body
    assert sheet_url in doc_with.html_body
    assert f"实时看板：{sheet_url}" in doc_with.text_body

    # Non-http(s) URL must be ignored
    doc_bad = generate_daily_briefing(
        snap,
        pdi_ok,
        constitution,
        decision_snapshot=tradable_snap,
        dashboard_url="javascript:alert(1)",
    )
    assert "javascript:" not in doc_bad.html_body
    assert "打开实时 Google Sheets 看板" not in doc_bad.html_body

    # None omits CTA
    doc_none = generate_daily_briefing(
        snap, pdi_ok, constitution, decision_snapshot=tradable_snap, dashboard_url=None
    )
    assert "打开实时 Google Sheets 看板" not in doc_none.html_body

    # P0 blocked card also renders CTA when valid URL is provided
    pdi_blocked = pdi_ok.model_copy(
        update={"blocked_by_dq": True, "dq_block_reasons": ["MISSING_PRICE"]}
    )
    doc_p0 = generate_daily_briefing(
        snap, pdi_blocked, constitution, decision_snapshot=tradable_snap, dashboard_url=sheet_url
    )
    assert "打开实时 Google Sheets 看板" in doc_p0.html_body
    assert f"实时看板：{sheet_url}" in doc_p0.text_body


def test_cli_sync_dashboard_csv_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_file = tmp_path / "payload.json"
    code = cli_main(
        [
            "sync-dashboard",
            "--source",
            "csv",
            "--dry-run",
            "--output-json",
            str(out_file),
        ]
    )
    assert code == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["data_source"] == "csv"
    assert captured["webhook_pushed"] is False
    assert captured["dry_run"] is True
    assert captured["overview_rows"] >= 40
    assert captured["holding_rows"] > 0
    assert out_file.is_file()
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["schema_version"] == "1.0"
    assert "bucket_summary" in saved["strategy_blocks"]


def test_dashboard_sync_prd_v1_8_columns_watchlist_and_escalation() -> None:
    constitution = load_constitution(Path("config/investment_constitution.yaml"))
    snap = _sample_multi_broker_snapshot()
    tradable_snap, _ = split_401k_from_snapshot(snap)

    # Trailing Holdings cols 18..20, index_valuations cols 8..9, and satellite_watchlist block
    d_watch = DossierSummary(
        symbol="NVDA",
        status="healthy",
        asset_track="SATELLITE_STOCK",
        percentile_confidence="HIGH",
        buy_zone_price=Decimal("100"),
        starter_buy_price=Decimal("125"),
        fair_value_mid_price=Decimal("140"),
        trim_zone_price=Decimal("180"),
        estimated_5y_irr_pct=Decimal("12.0"),
        industry_slug="semis",
        last_reviewed=date(2026, 12, 10),
        valid_until=date(2027, 3, 10),
    )
    pdi_wl = evaluate_portfolio_decisions(
        tradable_snap,
        constitution,
        dossiers={"NVDA": d_watch},
        watchlist_prices={"NVDA": Decimal("115")},
    )
    payload_wl = build_dashboard_payload(
        snap,
        pdi_wl,
        constitution,
        decision_snapshot=tradable_snap,
    )
    assert len(payload_wl.holdings[0]) == 21
    assert len(payload_wl.strategy_blocks["index_valuations"][0]) == 10
    assert "satellite_watchlist" in payload_wl.strategy_blocks
    wl_rows = payload_wl.strategy_blocks["satellite_watchlist"][1:]
    assert any(r[0] == "NVDA" and r[1] == "观察池" and r[2] == "GREEN_STARTER" for r in wl_rows)
    ov_wl = {r[0]: r[1] for r in payload_wl.overview[1:]}
    assert ov_wl["status_level"] == "ATTENTION"

    # EXIT_KILL_CRITERIA escalates to ATTENTION
    d_exit = d_watch.model_copy(
        update={
            "symbol": "MCD",
            "kill_criteria_triggered": True,
            "kill_criteria_reasons": ["Broken unit economics"],
        }
    )
    pdi_exit = evaluate_portfolio_decisions(tradable_snap, constitution, dossiers={"MCD": d_exit})
    payload_exit = build_dashboard_payload(
        snap, pdi_exit, constitution, decision_snapshot=tradable_snap
    )
    ov_exit = {r[0]: r[1] for r in payload_exit.overview[1:]}
    assert ov_exit["status_level"] == "ATTENTION"

    # PROFIT_TAKE_TRIM escalates to ATTENTION
    d_trim = d_watch.model_copy(
        update={
            "symbol": "MCD",
            "trim_zone_price": Decimal("100"),
            "estimated_5y_irr_pct": Decimal("4.0"),
        }
    )
    pdi_trim = evaluate_portfolio_decisions(tradable_snap, constitution, dossiers={"MCD": d_trim})
    payload_trim = build_dashboard_payload(
        snap, pdi_trim, constitution, decision_snapshot=tradable_snap
    )
    ov_trim = {r[0]: r[1] for r in payload_trim.overview[1:]}
    assert ov_trim["status_level"] == "ATTENTION"

