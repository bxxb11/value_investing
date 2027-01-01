"""Command-line entry point for Phase 0, Phase 1, and Phase 2 workflows."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from investment_agent.briefing.dashboard_sync import (
    DashboardWebhookConfig,
    build_dashboard_payload,
    push_dashboard_to_sheets,
)
from investment_agent.briefing.email_sender import EmailConfig, send_briefing_email
from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.config.constitution import (
    InvestmentConstitution,
    ParameterStatus,
    load_constitution,
    save_constitution,
)
from investment_agent.data_sources.market_data import (
    MarketDataProvider,
    YFinanceMarketDataProvider,
    fetch_benchmark_ath_drawdown,
    fetch_core_index_valuations,
    fetch_fred_hy_oas,
)
from investment_agent.data_sources.sec_edgar import FundamentalSummary, SecEdgarClient
from investment_agent.decisions.challenge import generate_pre_trade_challenge
from investment_agent.decisions.journal import (
    DecisionLog,
    DecisionState,
    JsonlDecisionJournal,
)
from investment_agent.goal_tracker import (
    format_goal_simulation_markdown,
    simulate_retirement_goal,
)
from investment_agent.ingestion.deduplicator import deduplicate_transactions
from investment_agent.ingestion.fidelity import (
    parse_fidelity_positions_csv,
    parse_fidelity_transactions_csv,
)
from investment_agent.ingestion.robin_stocks_client import (
    fetch_robin_stocks_bundle,
    interactive_login,
)
from investment_agent.ingestion.robinhood import (
    parse_robinhood_positions_csv,
    parse_robinhood_transactions_csv,
)
from investment_agent.ingestion.robinhood_live import normalize_robinhood_payload
from investment_agent.ingestion.robinhood_mcp_client import (
    RobinhoodMcpSyncClient,
    load_payload_file,
)
from investment_agent.ingestion.snaptrade_client import (
    SnapTradeReadOnlyClient,
    normalize_snaptrade_bundle,
)
from investment_agent.ingestion.transfers import detect_internal_transfers
from investment_agent.knowledge import (
    InvalidationTriggers,
    KnowledgeContext,
    KnowledgeStore,
    OverrideScope,
    RejectionCategory,
    ScopedOverride,
    build_knowledge_context,
)
from investment_agent.mcp.readonly_proxy import ReadOnlyMcpProxy, resolve_upstream_command
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    CashBalance,
    MarketPrice,
    PortfolioSnapshot,
    Position,
    Transaction,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import (
    FundamentalsStatus,
    PDIRunResult,
    ThesisRecord,
    ValuationAnchor,
)
from investment_agent.portfolio.snapshot import (
    build_portfolio_snapshot,
    is_non_decision_account,
    refresh_snapshot_with_market_prices,
    split_non_decision_from_snapshot,
)
from investment_agent.storage.repository import SupabaseConfig
from investment_agent.storage.supabase_repo import SupabasePortfolioRepository
from investment_agent.strategy import (
    BenchmarkDrawdownSnapshot,
    DCARoutingPlan,
    IndexValuationSnapshot,
    RebalanceReport,
    check_rebalance_5_25,
    evaluate_shield_deployment,
    format_shield_markdown,
    format_strategy_markdown,
    route_monthly_dca,
)
from investment_agent.tax import (
    HoldingTerm,
    RobinhoodTaxReport,
    analyze_robinhood_taxes,
    evaluate_tax_switch,
    format_tax_report_markdown,
    format_tax_switch_markdown,
)


def _parse_cli_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _cmd_validate_constitution(config_path: Path) -> int:
    constitution = load_constitution(config_path)
    payload = {
        "version": constitution.version,
        "execution_mode": constitution.execution_mode,
        "brokers": constitution.confirmed_baseline.brokers,
        "active_brokers": constitution.confirmed_baseline.active_brokers,
        "portfolio_scale_usd": str(constitution.confirmed_baseline.portfolio_scale_usd),
        "active_portfolio_scale_usd": (
            str(constitution.confirmed_baseline.active_portfolio_scale_usd)
            if constitution.confirmed_baseline.active_portfolio_scale_usd is not None
            else None
        ),
        "pending_parameters": constitution.pending_parameter_names(),
        "status": "VALID",
    }
    print(json.dumps(payload, indent=2))
    return 0


def _cmd_update_constitution(
    *,
    config_path: Path,
    param_name: str,
    raw_value: str,
    status_str: str,
    blocking: bool | None,
    reason: str,
) -> int:
    constitution = load_constitution(config_path)
    parsed_value = _parse_cli_value(raw_value)
    updated = constitution.update_parameter(
        param_name,
        parsed_value,
        status=ParameterStatus(status_str),
        blocking=blocking,
        reason=reason,
    )
    save_constitution(constitution, config_path)
    print(
        json.dumps(
            {
                "parameter": param_name,
                "value": updated.value,
                "status": updated.status.value,
                "blocking": updated.blocking,
                "updated_at": constitution.updated_at,
            },
            indent=2,
        )
    )
    return 0


def _build_snapshot_from_inputs(
    *,
    fidelity_positions: Path | None,
    robinhood_positions: Path | None,
    fidelity_tx: Path | None,
    robinhood_tx: Path | None,
    as_of_date: date | None,
) -> tuple[PortfolioSnapshot, int]:
    snapshot_ts = (
        datetime(as_of_date.year, as_of_date.month, as_of_date.day, 16, 0, tzinfo=UTC)
        if as_of_date
        else datetime.now(UTC)
    )
    ref_date = snapshot_ts.date()

    accounts: list[Account] = []
    positions: list[Position] = []
    cash_balances: list[CashBalance] = []

    if fidelity_positions is not None:
        fid_accts, fid_pos, fid_cash = parse_fidelity_positions_csv(
            fidelity_positions, as_of=snapshot_ts
        )
        accounts.extend(fid_accts)
        positions.extend(fid_pos)
        cash_balances.extend(fid_cash)

    if robinhood_positions is not None:
        rh_accts, rh_pos, rh_cash = parse_robinhood_positions_csv(
            robinhood_positions, as_of=snapshot_ts
        )
        accounts.extend(rh_accts)
        positions.extend(rh_pos)
        cash_balances.extend(rh_cash)

    raw_txs = []
    if fidelity_tx is not None:
        raw_txs.extend(parse_fidelity_transactions_csv(fidelity_tx))
    if robinhood_tx is not None:
        raw_txs.extend(parse_robinhood_transactions_csv(robinhood_tx))

    dedup = deduplicate_transactions(raw_txs)
    transfers = detect_internal_transfers(dedup.unique_transactions)

    market_prices = [
        MarketPrice(
            symbol=pos.symbol,
            price_date=ref_date,
            close_price=pos.market_price,
            source="csv_last_price",
        )
        for pos in positions
        if pos.market_price is not None
    ]

    snapshot = build_portfolio_snapshot(
        accounts=accounts,
        positions=positions,
        cash_balances=cash_balances,
        transactions=transfers.transactions,
        market_prices=market_prices,
        extra_dq_issues=dedup.dq_issues,
        as_of=snapshot_ts,
        reference_date=ref_date,
    )
    return snapshot, len(transfers.matched_pairs)


def _extract_account_tax_types(constitution: InvestmentConstitution) -> dict[str, AccountType]:
    param = constitution.parameters.get("account_tax_types")
    if param is None or not isinstance(param.value, dict):
        return {}
    mapping: dict[str, AccountType] = {}
    for key, val in param.value.items():
        try:
            mapping[str(key)] = AccountType(str(val))
        except ValueError:
            mapping[str(key)] = AccountType.UNKNOWN
    return mapping


def _build_supabase_repo() -> SupabasePortfolioRepository | None:
    cfg = SupabaseConfig.from_env()
    if cfg.url and cfg.service_role_key:
        return SupabasePortfolioRepository(cfg)
    return None


def _cmd_reconcile(
    *,
    fidelity_positions: Path | None,
    robinhood_positions: Path | None,
    fidelity_tx: Path | None,
    robinhood_tx: Path | None,
    as_of_date: date | None,
) -> int:
    if fidelity_positions is None and robinhood_positions is None:
        raise ValueError(
            "At least one of --fidelity-positions or --robinhood-positions is required."
        )
    snapshot, transfer_pairs = _build_snapshot_from_inputs(
        fidelity_positions=fidelity_positions,
        robinhood_positions=robinhood_positions,
        fidelity_tx=fidelity_tx,
        robinhood_tx=robinhood_tx,
        as_of_date=as_of_date,
    )
    output = {
        "as_of": snapshot.as_of.isoformat(),
        "accounts": [a.account_id for a in snapshot.accounts],
        "net_liquidation_value": str(snapshot.net_liquidation_value),
        "invested_value": str(snapshot.invested_value),
        "total_cash": str(snapshot.total_cash),
        "net_external_contributions": str(snapshot.net_external_contributions),
        "internal_transfer_pairs_detected": transfer_pairs,
        "reconciliation_passed": snapshot.reconciliation.passed,
        "dq_status": snapshot.dq_report.status.value,
        "dq_passed": snapshot.dq_report.passed,
        "aggregated_positions": [
            {
                "symbol": item.symbol,
                "total_quantity": str(item.total_quantity),
                "weighted_average_cost": (
                    str(item.weighted_average_cost) if item.weighted_average_cost else None
                ),
                "total_market_value": str(item.total_market_value),
                "weight_pct": str(item.weight_pct),
                "accounts": [b.account_id for b in item.account_breakdown],
            }
            for item in snapshot.aggregated_positions
        ],
    }
    print(json.dumps(output, indent=2))
    return 0 if snapshot.dq_report.passed else 1


def _load_pdi_inputs(
    valuations_path: Path | None,
) -> tuple[dict[str, str], dict[str, ThesisRecord], dict[str, ValuationAnchor]]:
    if valuations_path is None or not valuations_path.exists():
        return {}, {}, {}
    raw = yaml.safe_load(valuations_path.read_text(encoding="utf-8")) or {}
    sectors = {str(k).upper(): str(v) for k, v in (raw.get("sectors") or {}).items()}
    theses: dict[str, ThesisRecord] = {}
    for sym, node in (raw.get("theses") or {}).items():
        as_of_raw = node.get("as_of")
        last_rev_raw = node.get("last_reviewed")
        theses[str(sym).upper()] = ThesisRecord(
            symbol=str(sym).upper(),
            status=FundamentalsStatus(node.get("status", "healthy")),
            thesis_summary=node.get("thesis_summary", ""),
            moat_width=node.get("moat_width"),
            earnings_quality_grade=node.get("earnings_quality_grade"),
            capital_allocation_grade=node.get("capital_allocation_grade"),
            kill_criteria=node.get("kill_criteria") or [],
            as_of=date.fromisoformat(str(as_of_raw)) if as_of_raw else None,
            last_reviewed=date.fromisoformat(str(last_rev_raw)) if last_rev_raw else None,
        )
    valuations: dict[str, ValuationAnchor] = {}
    for sym, node in (raw.get("valuations") or {}).items():
        as_of_val = node.get("as_of")
        valuations[str(sym).upper()] = ValuationAnchor(
            symbol=str(sym).upper(),
            bear_value=Decimal(str(node["bear_value"])),
            base_value=Decimal(str(node["base_value"])),
            bull_value=Decimal(str(node["bull_value"])),
            assumptions_stale=bool(node.get("assumptions_stale", False)),
            as_of=date.fromisoformat(str(as_of_val)) if as_of_val else None,
            source_ref=str(node.get("source_ref", "")),
        )
    return sectors, theses, valuations


def _fetch_equity_fundamentals(
    snapshot: PortfolioSnapshot,
    client: SecEdgarClient | None,
) -> dict[str, FundamentalSummary]:
    """Fetch SEC EDGAR summaries for equity holdings; fail softly on transient errors."""
    if client is None:
        return {}
    ref_day = snapshot.as_of.date()
    summaries: dict[str, FundamentalSummary] = {}
    for agg in snapshot.aggregated_positions:
        if agg.asset_type != AssetType.EQUITY:
            continue
        sym = agg.symbol.upper()
        try:
            summaries[sym] = client.fetch_fundamental_summary(sym, reference_date=ref_day)
        except Exception:
            continue
    return summaries


def _cmd_robinhood_readonly_mcp(
    *,
    backend: str,
    mode: str,
    upstream_cmd: list[str] | None,
) -> int:
    cleaned_cmd = [arg for arg in (upstream_cmd or []) if arg != "--"]
    cmd = resolve_upstream_command(backend=backend, mode=mode, custom_cmd=cleaned_cmd or None)
    proxy = ReadOnlyMcpProxy()
    return proxy.run_stdio(cmd)


def _merge_with_other_brokers(
    *,
    repo: SupabasePortfolioRepository | None,
    synced_brokers: set[str],
    accounts: list[Account],
    positions: list[Position],
    cash_balances: list[CashBalance],
) -> tuple[list[Account], list[Position], list[CashBalance], list[str]]:
    """Preserve previously persisted accounts/positions/cash for non-synced brokers.

    Prevents syncing Fidelity from dropping Robinhood (or vice versa) when writing
    a unified snapshot to Supabase.
    """
    if repo is None or not hasattr(repo, "latest_snapshot"):
        return accounts, positions, cash_balances, []
    try:
        persisted = repo.latest_snapshot(passed_only=False)
    except Exception:
        return accounts, positions, cash_balances, []
    if persisted is None:
        return accounts, positions, cash_balances, []

    _, prev_snapshot = persisted
    normalized_synced = {b.lower() for b in synced_brokers}
    preserved_accounts = [
        a for a in prev_snapshot.accounts if a.broker.value.lower() not in normalized_synced
    ]
    preserved_positions = [
        p for p in prev_snapshot.positions if p.broker.value.lower() not in normalized_synced
    ]
    preserved_cash = [
        c for c in prev_snapshot.cash_balances if c.broker.value.lower() not in normalized_synced
    ]
    preserved_brokers = sorted({a.broker.value for a in preserved_accounts})
    if not preserved_accounts:
        return accounts, positions, cash_balances, []

    existing_ids = {a.account_id for a in accounts}
    merged_accounts = accounts + [a for a in preserved_accounts if a.account_id not in existing_ids]
    merged_positions = positions + preserved_positions
    merged_cash = cash_balances + preserved_cash
    return merged_accounts, merged_positions, merged_cash, preserved_brokers


def _fetch_sync_market_prices(
    *,
    accounts: list[Account],
    positions: list[Position],
    live_prices: bool,
    ref_date: date,
    sync_source: str,
    market_provider: MarketDataProvider | None = None,
    non_decision_brokers: list[str] | None = None,
) -> list[MarketPrice]:
    """Fetch live prices for decision holdings and carry forward broker NAV for non-decision gaps."""
    if not live_prices or not positions:
        return [
            MarketPrice(
                symbol=pos.symbol,
                price_date=ref_date,
                close_price=pos.market_price,
                source=sync_source,
            )
            for pos in positions
            if pos.market_price is not None
        ]

    excluded_ids = {
        acct.account_id
        for acct in accounts
        if is_non_decision_account(acct, non_decision_brokers=non_decision_brokers)
    }
    provider = market_provider or YFinanceMarketDataProvider()
    symbols = sorted({pos.symbol for pos in positions if pos.account_id not in excluded_ids})
    market_prices = list(provider.fetch_latest_prices(symbols)) if symbols else []
    fetched_syms = {mp.symbol.upper() for mp in market_prices}
    for pos in positions:
        sym = pos.symbol.upper()
        if sym not in fetched_syms and pos.market_price is not None:
            market_prices.append(
                MarketPrice(
                    symbol=pos.symbol,
                    price_date=ref_date,
                    close_price=pos.market_price,
                    source=(
                        "broker_nav_carryforward"
                        if pos.account_id in excluded_ids
                        else sync_source
                    ),
                )
            )
            fetched_syms.add(sym)
    return market_prices


def _cmd_sync_robinhood(
    *,
    config_path: Path,
    payload_json: Path | None,
    backend: str,
    mode: str,
    upstream_cmd: list[str] | None,
    save_supabase: bool | None,
    live_prices: bool,
    as_of_date: date | None,
    market_provider: MarketDataProvider | None = None,
    repo: SupabasePortfolioRepository | None = None,
) -> int:
    constitution = load_constitution(config_path)
    account_types = _extract_account_tax_types(constitution)
    snapshot_ts = (
        datetime(as_of_date.year, as_of_date.month, as_of_date.day, 16, 0, tzinfo=UTC)
        if as_of_date
        else datetime.now(UTC)
    )
    ref_date = as_of_date or snapshot_ts.date()

    if payload_json is not None:
        raw_payload = load_payload_file(payload_json)
        sync_source = f"payload:{payload_json.name}"
    elif backend == "robin-stocks":
        raw_payload = fetch_robin_stocks_bundle()
        sync_source = "robin_stocks:readonly"
    else:
        cleaned_cmd = [arg for arg in (upstream_cmd or []) if arg != "--"]
        with RobinhoodMcpSyncClient.for_backend(
            backend=backend,
            mode=mode,
            custom_cmd=cleaned_cmd or None,
        ) as client:
            raw_payload = client.fetch_portfolio_bundle()
        sync_source = f"mcp:{backend}:{mode}"

    accounts, positions, cash_balances, raw_txs = normalize_robinhood_payload(
        raw_payload,
        as_of=snapshot_ts,
        source=sync_source,
        account_types=account_types,
    )
    dedup = deduplicate_transactions(raw_txs)
    transfers = detect_internal_transfers(dedup.unique_transactions)

    active_repo = repo
    if active_repo is None and save_supabase is not False:
        active_repo = _build_supabase_repo()
    should_save = (save_supabase is True) or (save_supabase is None and active_repo is not None)
    if save_supabase is True and active_repo is None:
        raise ValueError(
            "--save-supabase requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY are not set."
        )

    preserved_brokers: list[str] = []
    if should_save and active_repo is not None:
        accounts, positions, cash_balances, preserved_brokers = _merge_with_other_brokers(
            repo=active_repo,
            synced_brokers={"robinhood"},
            accounts=accounts,
            positions=positions,
            cash_balances=cash_balances,
        )

    market_prices: list[MarketPrice] = []
    if live_prices and positions:
        provider = market_provider or YFinanceMarketDataProvider()
        symbols = sorted({pos.symbol for pos in positions})
        market_prices = provider.fetch_latest_prices(symbols)
    else:
        market_prices = [
            MarketPrice(
                symbol=pos.symbol,
                price_date=ref_date,
                close_price=pos.market_price,
                source=sync_source,
            )
            for pos in positions
            if pos.market_price is not None
        ]

    snapshot = build_portfolio_snapshot(
        accounts=accounts,
        positions=positions,
        cash_balances=cash_balances,
        transactions=transfers.transactions,
        market_prices=market_prices,
        extra_dq_issues=dedup.dq_issues,
        as_of=snapshot_ts,
        reference_date=ref_date,
    )

    snapshot_id: int | None = None
    inserted_txs = 0
    repaired_null_txs = 0
    if should_save and active_repo is not None:
        active_repo.upsert_accounts(accounts)
        repaired_null_txs = (
            active_repo.delete_null_symbol_transactions(transfers.transactions)
            if hasattr(active_repo, "delete_null_symbol_transactions")
            else 0
        )
        inserted_txs = active_repo.append_transactions(transfers.transactions)
        snapshot_id = active_repo.save_snapshot(snapshot)
        if market_prices:
            active_repo.save_market_prices(market_prices)

    print(
        json.dumps(
            {
                "source": sync_source,
                "as_of": snapshot.as_of.isoformat(),
                "accounts": [a.account_id for a in snapshot.accounts],
                "preserved_brokers": preserved_brokers,
                "net_liquidation_value": str(snapshot.net_liquidation_value),
                "invested_value": str(snapshot.invested_value),
                "total_cash": str(snapshot.total_cash),
                "transactions_parsed": len(transfers.transactions),
                "transactions_repaired_null_symbol": repaired_null_txs,
                "transactions_inserted": inserted_txs,
                "reconciliation_passed": snapshot.reconciliation.passed,
                "dq_status": snapshot.dq_report.status.value,
                "dq_passed": snapshot.dq_report.passed,
                "saved_to_supabase": bool(should_save and active_repo is not None),
                "snapshot_id": snapshot_id,
                "aggregated_positions": [
                    {
                        "symbol": item.symbol,
                        "total_quantity": str(item.total_quantity),
                        "total_market_value": str(item.total_market_value),
                        "weight_pct": str(item.weight_pct),
                    }
                    for item in snapshot.aggregated_positions
                ],
            },
            indent=2,
        )
    )
    return 0 if snapshot.dq_report.passed else 1


def _cmd_sync_snaptrade(
    *,
    config_path: Path,
    broker_filter: str | None,
    profile_name: str | None,
    settings_file: Path | None,
    payload_json: Path | None,
    save_supabase: bool | None,
    live_prices: bool,
    as_of_date: date | None,
    snaptrade_client: SnapTradeReadOnlyClient | None = None,
    market_provider: MarketDataProvider | None = None,
    repo: SupabasePortfolioRepository | None = None,
) -> int:
    constitution = load_constitution(config_path)
    account_types = _extract_account_tax_types(constitution)
    snapshot_ts = (
        datetime(as_of_date.year, as_of_date.month, as_of_date.day, 16, 0, tzinfo=UTC)
        if as_of_date
        else datetime.now(UTC)
    )
    ref_date = as_of_date or snapshot_ts.date()

    effective_filter = (
        None if (not broker_filter or broker_filter.lower() == "all") else broker_filter
    )

    if payload_json is not None:
        raw_bundle = load_payload_file(payload_json)
        sync_source = f"snaptrade_payload:{payload_json.name}"
    else:
        client = snaptrade_client or SnapTradeReadOnlyClient(
            profile_name=profile_name,
            settings_path=settings_file,
        )
        raw_bundle = client.fetch_bundle(broker_filter=effective_filter)
        sync_source = f"snaptrade:readonly:{effective_filter or 'all'}"

    accounts, positions, cash_balances = normalize_snaptrade_bundle(
        raw_bundle,
        as_of=snapshot_ts,
        source=sync_source,
        account_types=account_types,
    )
    synced_brokers = {a.broker.value.lower() for a in accounts}
    if not synced_brokers and effective_filter:
        synced_brokers = {effective_filter.lower()}

    active_repo = repo
    if active_repo is None and save_supabase is not False:
        active_repo = _build_supabase_repo()
    should_save = (save_supabase is True) or (save_supabase is None and active_repo is not None)
    if save_supabase is True and active_repo is None:
        raise ValueError(
            "--save-supabase requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY are not set."
        )

    preserved_brokers: list[str] = []
    if should_save and active_repo is not None:
        accounts, positions, cash_balances, preserved_brokers = _merge_with_other_brokers(
            repo=active_repo,
            synced_brokers=synced_brokers,
            accounts=accounts,
            positions=positions,
            cash_balances=cash_balances,
        )

    market_prices = _fetch_sync_market_prices(
        accounts=accounts,
        positions=positions,
        live_prices=live_prices,
        ref_date=ref_date,
        sync_source=sync_source,
        market_provider=market_provider,
        non_decision_brokers=constitution.confirmed_baseline.non_decision_brokers,
    )

    snapshot = build_portfolio_snapshot(
        accounts=accounts,
        positions=positions,
        cash_balances=cash_balances,
        transactions=[],
        market_prices=market_prices,
        extra_dq_issues=[],
        as_of=snapshot_ts,
        reference_date=ref_date,
    )

    snapshot_id: int | None = None
    if should_save and active_repo is not None:
        active_repo.upsert_accounts(accounts)
        snapshot_id = active_repo.save_snapshot(snapshot)
        if market_prices:
            active_repo.save_market_prices(market_prices)

    print(
        json.dumps(
            {
                "source": sync_source,
                "as_of": snapshot.as_of.isoformat(),
                "accounts": [a.account_id for a in snapshot.accounts],
                "synced_brokers": sorted(synced_brokers),
                "preserved_brokers": preserved_brokers,
                "net_liquidation_value": str(snapshot.net_liquidation_value),
                "invested_value": str(snapshot.invested_value),
                "total_cash": str(snapshot.total_cash),
                "reconciliation_passed": snapshot.reconciliation.passed,
                "dq_status": snapshot.dq_report.status.value,
                "dq_passed": snapshot.dq_report.passed,
                "saved_to_supabase": bool(should_save and active_repo is not None),
                "snapshot_id": snapshot_id,
                "aggregated_positions": [
                    {
                        "symbol": item.symbol,
                        "total_quantity": str(item.total_quantity),
                        "total_market_value": str(item.total_market_value),
                        "weight_pct": str(item.weight_pct),
                    }
                    for item in snapshot.aggregated_positions
                ],
            },
            indent=2,
        )
    )
    return 0 if snapshot.dq_report.passed else 1


def _build_benchmark_drawdown(
    benchmark_symbol: str,
    *,
    as_of: datetime,
    offline: bool,
) -> BenchmarkDrawdownSnapshot:
    if offline:
        return BenchmarkDrawdownSnapshot(
            as_of=as_of,
            benchmark_symbol=benchmark_symbol.upper(),
            current_price=Decimal("520.00"),
            ath_price=Decimal("540.00"),
            drawdown_ath_pct=Decimal("-3.70"),
            hy_oas_pct=Decimal("3.40"),
            hy_oas_date=as_of.date().isoformat(),
            source="offline_sample",
        )
    px, ath, dd = fetch_benchmark_ath_drawdown(benchmark_symbol)
    hy_oas, hy_oas_dt = fetch_fred_hy_oas()
    warnings: list[str] = []
    if dd is None:
        warnings.append(f"未能获取 {benchmark_symbol} 历史最高点(ATH)收盘价。")
    if hy_oas is None:
        warnings.append("未能拉取 FRED HY OAS (BAMLH0A0HYM2)，信用风险软刹车暂降级显示 N/A。")
    return BenchmarkDrawdownSnapshot(
        as_of=as_of,
        benchmark_symbol=benchmark_symbol.upper(),
        current_price=px,
        ath_price=ath,
        drawdown_ath_pct=dd,
        hy_oas_pct=hy_oas,
        hy_oas_date=hy_oas_dt,
        source="yfinance+fred",
        warnings=warnings,
    )


@dataclass
class _EvaluatedPortfolioContext:
    constitution: InvestmentConstitution
    active_brokers: set[str]
    data_source: str
    snapshot_id: int | None
    snapshot: PortfolioSnapshot
    decision_snapshot: PortfolioSnapshot
    dca_plan: DCARoutingPlan | None
    rebalance_report: RebalanceReport | None
    pdi_result: PDIRunResult
    history_rows: list[dict[str, Any]]
    previous_nlv: Decimal | None
    previous_as_of: datetime | None
    deferred_decisions: list[DecisionLog]
    knowledge_context: KnowledgeContext
    index_valuations: list[IndexValuationSnapshot]
    tax_report: RobinhoodTaxReport | None = None


def _compact_tax_summary(tax_report: RobinhoodTaxReport | None) -> dict[str, Any] | None:
    if tax_report is None:
        return None
    return {
        "tax_year": tax_report.tax_year,
        "days_left": tax_report.days_left_in_tax_year,
        "ytd_sell_count": tax_report.ytd_sell_count,
        "ytd_net_proceeds_usd": str(tax_report.ytd_net_proceeds_usd),
        "basis_coverage_pct": str(tax_report.basis_coverage_pct),
        "net_realized_gain_loss_usd": str(tax_report.net_realized_gain_loss_usd),
        "estimated_tax_owed_usd": str(tax_report.estimated_tax_owed_usd),
        "max_potential_tax_saving_usd": str(tax_report.max_potential_tax_saving_usd),
        "wash_sale_count": tax_report.wash_sale_count,
        "has_incomplete_data": tax_report.has_incomplete_data,
        "top_action": tax_report.actions[0].title if tax_report.actions else "",
    }


def _evaluate_portfolio_context(
    *,
    config_path: Path,
    samples_dir: Path,
    valuations_path: Path | None,
    as_of_date: date | None,
    source: str = "auto",
    live_prices: bool | None = None,
    knowledge_dir: Path = Path("knowledge"),
    market_provider: MarketDataProvider | None = None,
    benchmark_snapshot: BenchmarkDrawdownSnapshot | None = None,
    edgar_client: SecEdgarClient | None = None,
    repo: SupabasePortfolioRepository | None = None,
    persist_side_effects: bool = False,
) -> _EvaluatedPortfolioContext | None:
    constitution = load_constitution(config_path)
    active = set(constitution.confirmed_baseline.active_brokers)
    active_repo = repo if repo is not None else _build_supabase_repo()
    store = KnowledgeStore(knowledge_dir)

    snapshot: PortfolioSnapshot | None = None
    snapshot_id: int | None = None
    data_source = "csv"

    if source in {"auto", "supabase"}:
        if active_repo is not None:
            persisted = active_repo.latest_snapshot(
                passed_only=True,
                active_brokers=sorted(active),
            )
            if persisted is not None:
                snapshot_id, snapshot = persisted
                data_source = "supabase"
            elif source == "supabase":
                print(
                    "No valid persisted snapshot found in Supabase for active brokers.",
                    file=sys.stderr,
                )
                return None
        elif source == "supabase":
            print(
                "--source supabase requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY "
                "are not configured.",
                file=sys.stderr,
            )
            return None

    if snapshot is None:
        fid_pos = samples_dir / "fidelity_positions_sample.csv" if "fidelity" in active else None
        fid_tx = samples_dir / "fidelity_transactions_sample.csv" if "fidelity" in active else None
        if "robinhood" in active:
            rh_110k = samples_dir / "robinhood_110k_sample.csv"
            rh_pos = rh_110k if rh_110k.exists() else samples_dir / "robinhood_positions_sample.csv"
            rh_tx = samples_dir / "robinhood_transactions_sample.csv"
        else:
            rh_pos = None
            rh_tx = None

        snapshot, _ = _build_snapshot_from_inputs(
            fidelity_positions=fid_pos,
            robinhood_positions=rh_pos,
            fidelity_tx=fid_tx,
            robinhood_tx=rh_tx,
            as_of_date=as_of_date or date(2026, 11, 27),
        )
        data_source = "csv"

    effective_valuations_path = valuations_path
    if effective_valuations_path is None and data_source == "csv":
        candidate_val = samples_dir / "valuations_sample.yaml"
        if candidate_val.is_file():
            effective_valuations_path = candidate_val
    sectors, theses, valuations = _load_pdi_inputs(effective_valuations_path)

    use_live_prices = (data_source == "supabase") if live_prices is None else live_prices
    non_decision_brokers = constitution.confirmed_baseline.non_decision_brokers
    if use_live_prices and snapshot.positions:
        provider = market_provider or YFinanceMarketDataProvider()
        excluded_ids = {
            acct.account_id
            for acct in snapshot.accounts
            if is_non_decision_account(acct, non_decision_brokers=non_decision_brokers)
        }
        symbols = sorted(
            {pos.symbol for pos in snapshot.positions if pos.account_id not in excluded_ids}
        )
        fetched_prices = provider.fetch_latest_prices(symbols) if symbols else []
        missing_sectors = [sym for sym in symbols if sym not in sectors]
        if missing_sectors:
            fetched_sectors = provider.fetch_sectors(missing_sectors)
            sectors = {**fetched_sectors, **sectors}
        ref_date = as_of_date or date.today()
        refresh_ts = (
            datetime(ref_date.year, ref_date.month, ref_date.day, 16, 0, tzinfo=UTC)
            if as_of_date
            else datetime.now(UTC)
        )
        snapshot = refresh_snapshot_with_market_prices(
            snapshot,
            fetched_prices,
            reference_date=ref_date,
            as_of=refresh_ts,
            non_decision_brokers=non_decision_brokers,
        )
        if persist_side_effects and active_repo is not None and fetched_prices:
            active_repo.save_market_prices(fetched_prices)

    decision_snapshot, _ = split_non_decision_from_snapshot(
        snapshot,
        non_decision_brokers=non_decision_brokers,
    )

    dca_plan = None
    rebalance_report = None
    if constitution.allocation_strategy is not None:
        bench_sym = constitution.allocation_strategy.shield_deployment.benchmark_symbol
        effective_bench = benchmark_snapshot or _build_benchmark_drawdown(
            bench_sym,
            as_of=decision_snapshot.as_of,
            offline=not use_live_prices,
        )
        dca_plan = route_monthly_dca(
            decision_snapshot,
            constitution,
            benchmark=effective_bench,
        )
        rebalance_report = check_rebalance_5_25(decision_snapshot, constitution)

    overrides = store.load_overrides()
    dossiers = store.load_dossiers()
    industries_by_slug = {track.slug: track for track in store.load_industries()}

    held_syms = {pos.symbol.upper() for pos in decision_snapshot.positions}
    etf_sleeve_syms: set[str] = set()
    if constitution.allocation_strategy is not None:
        from investment_agent.config.constitution import SleeveRole

        for s_sym, s_cfg in constitution.allocation_strategy.resolved_sleeves().items():
            if s_cfg.role in {SleeveRole.CORE_ETF, SleeveRole.SHIELD}:
                etf_sleeve_syms.add(s_sym.upper())
                etf_sleeve_syms.update(p.upper() for p in s_cfg.proxy_symbols)
    watchlist_syms = sorted(
        sym
        for sym, dos in dossiers.items()
        if sym not in held_syms
        and sym not in etf_sleeve_syms
        and dos.asset_track.strip().upper() == "SATELLITE_STOCK"
    )

    active_edgar = (
        edgar_client
        if edgar_client is not None
        else (SecEdgarClient() if use_live_prices else None)
    )
    fundamentals_by_symbol = _fetch_equity_fundamentals(decision_snapshot, active_edgar)
    watchlist_prices: dict[str, Decimal] = {}
    if watchlist_syms and use_live_prices:
        wl_provider = market_provider or YFinanceMarketDataProvider()
        wl_fetched = wl_provider.fetch_latest_prices(watchlist_syms)
        watchlist_prices = {mp.symbol.upper(): mp.close_price for mp in wl_fetched}
        if active_edgar is not None:
            for w_sym in watchlist_syms:
                if w_sym not in fundamentals_by_symbol:
                    try:
                        summary = active_edgar.fetch_fundamental_summary(
                            w_sym,
                            reference_date=decision_snapshot.as_of.date(),
                        )
                        fundamentals_by_symbol[w_sym] = summary
                    except Exception:
                        continue

    pdi_result = evaluate_portfolio_decisions(
        decision_snapshot,
        constitution,
        dossiers=dossiers,
        theses=theses,
        valuations=valuations,
        sector_by_symbol=sectors,
        fundamentals_by_symbol=fundamentals_by_symbol or None,
        overrides=overrides,
        watchlist_prices=watchlist_prices or None,
        industries_by_slug=industries_by_slug or None,
    )
    if (
        persist_side_effects
        and active_repo is not None
        and snapshot_id is not None
        and pdi_result.recommendations
    ):
        active_repo.save_recommendations(snapshot_id, pdi_result.recommendations)

    history_rows: list[dict[str, Any]] = []
    previous_nlv: Decimal | None = None
    previous_as_of: datetime | None = None
    deferred_decisions: list[DecisionLog] = []

    if active_repo is not None:
        import contextlib

        with contextlib.suppress(Exception):
            history_rows = active_repo.list_snapshot_history(limit=365, passed_only=False)
            for row in reversed(history_rows):
                row_id = row.get("id")
                row_as_of_raw = row.get("as_of")
                if snapshot_id is not None and row_id == snapshot_id:
                    continue
                if row_as_of_raw and str(row_as_of_raw)[:10] == snapshot.as_of.date().isoformat():
                    continue
                previous_nlv = Decimal(str(row["net_liquidation_value"]))
                if row_as_of_raw:
                    previous_as_of = datetime.fromisoformat(
                        str(row_as_of_raw).replace("Z", "+00:00")
                    )
                break
        with contextlib.suppress(Exception):
            deferred_decisions = [
                d
                for d in active_repo.list_decision_logs(limit=20)
                if d.decision_state == DecisionState.DEFERRED_WITH_REMINDER
            ]

    if not deferred_decisions:
        ledger_logs = store.load_decision_logs()
        legacy_logs = JsonlDecisionJournal().list_all()
        combined_logs = ledger_logs or legacy_logs
        deferred_decisions = [
            d
            for d in reversed(combined_logs)
            if d.decision_state == DecisionState.DEFERRED_WITH_REMINDER
        ][:5]

    knowledge_context = build_knowledge_context(
        store,
        pdi_result,
        constitution,
        as_of_date=snapshot.as_of.date(),
    )

    index_valuations = fetch_core_index_valuations(offline=not use_live_prices)

    tax_report: RobinhoodTaxReport | None = None
    if constitution.tax_profile.enabled and "robinhood" in active:
        rh_txs: list[Transaction] = []
        if data_source == "supabase" and active_repo is not None:
            import contextlib

            with contextlib.suppress(Exception):
                if hasattr(active_repo, "list_all_transactions"):
                    rh_txs = active_repo.list_all_transactions(broker="robinhood")
                else:
                    rh_txs = active_repo.list_transactions(limit=5000)
        elif data_source == "csv":
            rh_tx_path = samples_dir / "robinhood_transactions_sample.csv"
            if rh_tx_path.is_file():
                rh_txs = parse_robinhood_transactions_csv(rh_tx_path)
        tax_report = analyze_robinhood_taxes(
            snapshot,
            rh_txs,
            constitution,
            as_of_date=snapshot.as_of.date(),
        )

    return _EvaluatedPortfolioContext(
        constitution=constitution,
        active_brokers=active,
        data_source=data_source,
        snapshot_id=snapshot_id,
        snapshot=snapshot,
        decision_snapshot=decision_snapshot,
        dca_plan=dca_plan,
        rebalance_report=rebalance_report,
        pdi_result=pdi_result,
        history_rows=history_rows,
        previous_nlv=previous_nlv,
        previous_as_of=previous_as_of,
        deferred_decisions=deferred_decisions,
        knowledge_context=knowledge_context,
        index_valuations=index_valuations,
        tax_report=tax_report,
    )


def _cmd_daily_briefing(
    *,
    config_path: Path,
    samples_dir: Path,
    valuations_path: Path | None,
    dry_run: bool,
    as_of_date: date | None,
    source: str = "auto",
    live_prices: bool | None = None,
    knowledge_dir: Path = Path("knowledge"),
    market_provider: MarketDataProvider | None = None,
    benchmark_snapshot: BenchmarkDrawdownSnapshot | None = None,
    edgar_client: SecEdgarClient | None = None,
    repo: SupabasePortfolioRepository | None = None,
    dashboard_url: str | None = None,
) -> int:
    ctx = _evaluate_portfolio_context(
        config_path=config_path,
        samples_dir=samples_dir,
        valuations_path=valuations_path,
        as_of_date=as_of_date,
        source=source,
        live_prices=live_prices,
        knowledge_dir=knowledge_dir,
        market_provider=market_provider,
        benchmark_snapshot=benchmark_snapshot,
        edgar_client=edgar_client,
        repo=repo,
        persist_side_effects=True,
    )
    if ctx is None:
        return 1

    effective_dashboard_url = (
        dashboard_url if dashboard_url is not None else os.environ.get("DASHBOARD_URL")
    )
    briefing = generate_daily_briefing(
        ctx.snapshot,
        ctx.pdi_result,
        ctx.constitution,
        dca_plan=ctx.dca_plan,
        rebalance_report=ctx.rebalance_report,
        previous_nlv=ctx.previous_nlv,
        previous_as_of=ctx.previous_as_of,
        deferred_decisions=ctx.deferred_decisions,
        knowledge_context=ctx.knowledge_context,
        decision_snapshot=ctx.decision_snapshot,
        index_valuations=ctx.index_valuations,
        dashboard_url=effective_dashboard_url,
        tax_report=ctx.tax_report,
    )

    email_sent = send_briefing_email(briefing, EmailConfig.from_env(), dry_run=dry_run)
    shield_plan = ctx.dca_plan.shield_plan if ctx.dca_plan is not None else None
    print(
        json.dumps(
            {
                "data_source": ctx.data_source,
                "active_brokers": sorted(ctx.active_brokers),
                "broker_basis_dates": ctx.snapshot.broker_basis_dates,
                "net_liquidation_value": str(ctx.snapshot.net_liquidation_value),
                "dq_status": ctx.snapshot.dq_report.status.value,
                "is_no_action": briefing.is_no_action,
                "subject": briefing.subject,
                "email_sent": email_sent,
                "dca_routing": (
                    [
                        {"symbol": ln.symbol, "allocated_usd": str(ln.allocated_usd)}
                        for ln in ctx.dca_plan.lines
                    ]
                    if ctx.dca_plan is not None
                    else []
                ),
                "shield": (
                    {
                        "regime": shield_plan.regime.value,
                        "benchmark_symbol": shield_plan.benchmark.benchmark_symbol,
                        "drawdown_ath_pct": (
                            str(shield_plan.benchmark.drawdown_ath_pct)
                            if shield_plan.benchmark.drawdown_ath_pct is not None
                            else None
                        ),
                        "hy_oas_pct": (
                            str(shield_plan.benchmark.hy_oas_pct)
                            if shield_plan.benchmark.hy_oas_pct is not None
                            else None
                        ),
                        "credit_risk_warning": shield_plan.credit_risk_warning,
                        "target_shield_after_deploy_pct": (
                            str(shield_plan.target_shield_after_deploy_pct)
                            if shield_plan.target_shield_after_deploy_pct is not None
                            else None
                        ),
                        "recommended_deploy_usd": str(shield_plan.recommended_deploy_usd),
                        "deployment_routing": [
                            {"symbol": ln.symbol, "allocated_usd": str(ln.allocated_usd)}
                            for ln in shield_plan.deployment_lines
                        ],
                    }
                    if shield_plan is not None
                    else None
                ),
                "rebalance_needed": (
                    ctx.rebalance_report.needs_rebalance
                    if ctx.rebalance_report is not None
                    else False
                ),
                "p1_alerts": [a.model_dump(mode="json") for a in ctx.pdi_result.p1_alerts],
                "recommendations": [
                    {
                        "symbol": r.symbol,
                        "signal": r.display_signal,
                        "satellite_gate": (
                            r.satellite_gate.value if r.satellite_gate is not None else None
                        ),
                        "action": r.action.value if r.action is not None else None,
                        "priority": r.resolution_priority.value,
                        "rule_code": r.rule_code,
                        "fundamentals_status": r.fundamentals_status.value,
                        "assumptions_stale": r.assumptions_stale,
                        "active_override_id": r.active_override_id,
                        "weight_pct": str(r.portfolio_weight_pct),
                        "conflict_note": r.conflict_resolution_note,
                    }
                    for r in ctx.pdi_result.recommendations
                ],
                "review_triggers": [t.message for t in ctx.knowledge_context.review_triggers],
                "active_overrides": [
                    {
                        "override_id": ov.override_id,
                        "symbol": ov.symbol,
                        "days_remaining": ov.days_remaining,
                    }
                    for ov in ctx.knowledge_context.active_overrides
                ],
                "ips_warnings": ctx.pdi_result.ips_warnings,
                "tax_summary": _compact_tax_summary(ctx.tax_report),
            },
            indent=2,
        )
    )
    return 0


def _cmd_sync_dashboard(
    *,
    config_path: Path,
    samples_dir: Path,
    valuations_path: Path | None,
    dry_run: bool,
    as_of_date: date | None,
    source: str = "auto",
    live_prices: bool | None = None,
    knowledge_dir: Path = Path("knowledge"),
    output_json: Path | None = None,
    market_provider: MarketDataProvider | None = None,
    benchmark_snapshot: BenchmarkDrawdownSnapshot | None = None,
    edgar_client: SecEdgarClient | None = None,
    repo: SupabasePortfolioRepository | None = None,
) -> int:
    ctx = _evaluate_portfolio_context(
        config_path=config_path,
        samples_dir=samples_dir,
        valuations_path=valuations_path,
        as_of_date=as_of_date,
        source=source,
        live_prices=live_prices,
        knowledge_dir=knowledge_dir,
        market_provider=market_provider,
        benchmark_snapshot=benchmark_snapshot,
        edgar_client=edgar_client,
        repo=repo,
        persist_side_effects=False,
    )
    if ctx is None:
        return 1

    payload = build_dashboard_payload(
        ctx.snapshot,
        ctx.pdi_result,
        ctx.constitution,
        dca_plan=ctx.dca_plan,
        rebalance_report=ctx.rebalance_report,
        previous_nlv=ctx.previous_nlv,
        previous_as_of=ctx.previous_as_of,
        history_rows=ctx.history_rows,
        knowledge_context=ctx.knowledge_context,
        decision_snapshot=ctx.decision_snapshot,
        index_valuations=ctx.index_valuations,
        tax_report=ctx.tax_report,
    )

    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(payload.model_dump_json(indent=2), encoding="utf-8")

    push_result = push_dashboard_to_sheets(
        payload,
        DashboardWebhookConfig.from_env(),
        dry_run=dry_run,
    )

    overview_map = {row[0]: row[1] for row in payload.overview[1:] if len(row) >= 2}
    print(
        json.dumps(
            {
                "data_source": ctx.data_source,
                "as_of_date": payload.as_of_date,
                "status_level": overview_map.get("status_level"),
                "dq_status": overview_map.get("dq_status"),
                "total_nlv_usd": overview_map.get("total_nlv_usd"),
                "tradable_nlv_usd": overview_map.get("tradable_nlv_usd"),
                "overview_rows": len(payload.overview) - 1,
                "history_rows": len(payload.history_nlv_rows),
                "account_rows": len(payload.accounts) - 1,
                "holding_rows": len(payload.holdings) - 1,
                "strategy_blocks": {k: len(v) - 1 for k, v in payload.strategy_blocks.items()},
                "tax_blocks": {k: len(v) - 1 for k, v in payload.tax_blocks.items()},
                "tax_summary": _compact_tax_summary(ctx.tax_report),
                "output_json": str(output_json) if output_json is not None else None,
                "webhook_pushed": push_result.get("pushed", False),
                "dry_run": push_result.get("dry_run", dry_run),
            },
            indent=2,
        )
    )
    return 0


def _cmd_pre_trade_challenge(
    *,
    config_path: Path,
    samples_dir: Path,
    valuations_path: Path | None,
    symbol: str,
    proposed_action: str,
) -> int:
    constitution = load_constitution(config_path)
    rh_110k = samples_dir / "robinhood_110k_sample.csv"
    rh_pos = rh_110k if rh_110k.exists() else samples_dir / "robinhood_positions_sample.csv"
    snapshot, _ = _build_snapshot_from_inputs(
        fidelity_positions=None,
        robinhood_positions=rh_pos,
        fidelity_tx=None,
        robinhood_tx=None,
        as_of_date=date(2026, 11, 27),
    )
    _, theses, valuations = _load_pdi_inputs(valuations_path)
    challenge = generate_pre_trade_challenge(
        symbol=symbol,
        proposed_action=proposed_action,
        snapshot=snapshot,
        constitution=constitution,
        valuation=valuations.get(symbol.upper()),
        thesis=theses.get(symbol.upper()),
    )
    print(challenge.model_dump_json(indent=2))
    return 0


def _cmd_record_decision(
    *,
    symbol: str,
    state: DecisionState,
    recommended_action: str,
    price: Decimal | None,
    quantity: Decimal | None,
    reminder: str | None,
    reason: str | None,
    journal_path: Path,
    rec_id: str | None = None,
    rule_code: str | None = None,
    category: str | None = None,
    create_override: bool = False,
    expires_at: date | None = None,
    max_weight_pct: Decimal | None = None,
    price_below: Decimal | None = None,
    price_above: Decimal | None = None,
    knowledge_dir: Path = Path("knowledge"),
    config_path: Path = Path("config/investment_constitution.yaml"),
    as_of_date: date | None = None,
) -> int:
    sym = symbol.upper()
    entry = DecisionLog(
        symbol=sym,
        decision_state=state,
        recommended_action=recommended_action,
        executed_price=price,
        executed_quantity=quantity,
        reminder_condition=reminder,
        rejection_reason=reason,
        rec_id=rec_id,
        rule_code=rule_code,
        rejection_category=category,
    )
    journal = JsonlDecisionJournal(journal_path)
    journal.append(entry)

    created_override: ScopedOverride | None = None
    if create_override:
        if expires_at is None:
            raise ValueError("--create-override requires --expires-at YYYY-MM-DD.")
        suppressed = [recommended_action] if recommended_action.strip() else ["Trim"]
        created_date = as_of_date or date.today()
        constitution = load_constitution(config_path)
        max_ttl = constitution.engine_calibration.max_override_ttl_days
        store = KnowledgeStore(knowledge_dir)
        existing = store.load_overrides()
        ovr_id = f"OVR-{created_date.strftime('%Y%m%d')}-{len(existing) + 1:03d}"
        override = ScopedOverride(
            id=ovr_id,
            symbol=sym,
            scope=OverrideScope.PDI_ACTION,
            suppressed_actions=suppressed,
            rule_code=rule_code or "",
            reason=(reason or reminder or f"User override for {sym}").strip(),
            rejection_category=RejectionCategory(category) if category else RejectionCategory.OTHER,
            decision_log_ref=rec_id or f"{created_date.isoformat()}:{sym}",
            created_at=created_date,
            expires_at=expires_at,
            invalidation_triggers=InvalidationTriggers(
                max_weight_pct=max_weight_pct,
                price_below=price_below,
                price_above=price_above,
                require_fundamentals_healthy=True,
            ),
        )
        store.append_override(override, max_ttl_days=max_ttl)
        created_override = override

    payload: dict[str, Any] = json.loads(entry.model_dump_json())
    if created_override is not None:
        payload["created_override"] = json.loads(created_override.model_dump_json())
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _cmd_simulate_goal(
    *,
    config_path: Path,
    samples_dir: Path,
    source: str,
    initial_capital: Decimal | None,
    target_usd: Decimal,
    horizon_years: int,
    monthly_dca: Decimal | None,
    step_up_pct: Decimal,
    output_format: str,
) -> int:
    constitution = load_constitution(config_path)
    dca_amt = (
        monthly_dca
        if monthly_dca is not None
        else (constitution.get_parameter_decimal("dca_amount_usd") or Decimal("1300"))
    )
    warnings: list[str] = []
    if initial_capital is not None:
        active_cap = initial_capital
        cap_label = f"${initial_capital:,.0f}（手动指定基线）"
    else:
        snapshot = _resolve_snapshot_for_cli(
            constitution=constitution,
            samples_dir=samples_dir,
            source=source,
        )
        active_cap = snapshot.net_liquidation_value
        brokers_str = "+".join(sorted(constitution.confirmed_baseline.active_brokers))
        cap_label = f"${active_cap:,.0f}（当前 {brokers_str} 快照）"
        missing_brokers = sorted(
            set(constitution.confirmed_baseline.brokers)
            - set(constitution.confirmed_baseline.active_brokers)
        )
        if missing_brokers:
            warnings.append(
                f"当前快照仅包含活跃券商 ({brokers_str})，尚未合并 "
                f"{', '.join(missing_brokers)}；导入完整快照后请重跑 simulate-goal 校准缺口。"
            )

    report = simulate_retirement_goal(
        active_initial_capital_usd=active_cap,
        active_initial_capital_label=cap_label,
        monthly_contribution_usd=dca_amt,
        target_usd=target_usd,
        horizon_years=horizon_years,
        contribution_step_up_pct=step_up_pct,
        warnings=warnings,
    )
    if output_format == "json":
        print(report.model_dump_json(indent=2))
    else:
        print(format_goal_simulation_markdown(report))
    return 0


def _cmd_tax_report(
    *,
    config_path: Path,
    samples_dir: Path,
    source: str,
    tax_year: int | None,
    as_of_date: date | None,
    robinhood_tx: Path | None,
    st_rate: Decimal | None,
    lt_rate: Decimal | None,
    carryforward: Decimal | None,
    live_prices: bool | None,
    output_format: str,
    repo: SupabasePortfolioRepository | None = None,
    market_provider: MarketDataProvider | None = None,
) -> int:
    constitution = load_constitution(config_path)
    active = set(constitution.confirmed_baseline.active_brokers)
    active_repo = repo if repo is not None else _build_supabase_repo()

    snapshot: PortfolioSnapshot | None = None
    data_source = "csv"

    if source in {"auto", "supabase"}:
        if active_repo is not None:
            persisted = active_repo.latest_snapshot(
                passed_only=True,
                active_brokers=sorted(active),
            )
            if persisted is not None:
                _, snapshot = persisted
                data_source = "supabase"
            elif source == "supabase":
                print(
                    "No valid persisted snapshot found in Supabase for active brokers.",
                    file=sys.stderr,
                )
                return 1
        elif source == "supabase":
            print(
                "--source supabase requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY "
                "are not configured.",
                file=sys.stderr,
            )
            return 1

    if snapshot is None:
        fid_pos = samples_dir / "fidelity_positions_sample.csv" if "fidelity" in active else None
        fid_tx = samples_dir / "fidelity_transactions_sample.csv" if "fidelity" in active else None
        if "robinhood" in active:
            rh_110k = samples_dir / "robinhood_110k_sample.csv"
            rh_pos = rh_110k if rh_110k.exists() else samples_dir / "robinhood_positions_sample.csv"
            rh_tx_default = robinhood_tx or (samples_dir / "robinhood_transactions_sample.csv")
        else:
            rh_pos = None
            rh_tx_default = None
        snapshot, _ = _build_snapshot_from_inputs(
            fidelity_positions=fid_pos,
            robinhood_positions=rh_pos,
            fidelity_tx=fid_tx,
            robinhood_tx=rh_tx_default,
            as_of_date=as_of_date or date(2026, 11, 27),
        )
        data_source = "csv"

    use_live_prices = (data_source == "supabase") if live_prices is None else live_prices
    if use_live_prices and snapshot.positions:
        provider = market_provider or YFinanceMarketDataProvider()
        non_decision_brokers = constitution.confirmed_baseline.non_decision_brokers
        excluded_ids = {
            acct.account_id
            for acct in snapshot.accounts
            if is_non_decision_account(acct, non_decision_brokers=non_decision_brokers)
        }
        symbols = sorted(
            {pos.symbol for pos in snapshot.positions if pos.account_id not in excluded_ids}
        )
        fetched_prices = provider.fetch_latest_prices(symbols) if symbols else []
        ref_date = as_of_date or date.today()
        refresh_ts = (
            datetime(ref_date.year, ref_date.month, ref_date.day, 16, 0, tzinfo=UTC)
            if as_of_date
            else datetime.now(UTC)
        )
        snapshot = refresh_snapshot_with_market_prices(
            snapshot,
            fetched_prices,
            reference_date=ref_date,
            as_of=refresh_ts,
            non_decision_brokers=non_decision_brokers,
        )

    rh_txs: list[Transaction] = []
    if data_source == "supabase" and active_repo is not None:
        if hasattr(active_repo, "list_all_transactions"):
            rh_txs = active_repo.list_all_transactions(broker="robinhood")
        else:
            rh_txs = active_repo.list_transactions(limit=5000)
        if robinhood_tx is not None:
            rh_txs.extend(parse_robinhood_transactions_csv(robinhood_tx))
    else:
        tx_path = robinhood_tx or (samples_dir / "robinhood_transactions_sample.csv")
        if tx_path.is_file():
            rh_txs = parse_robinhood_transactions_csv(tx_path)

    effective_as_of = as_of_date or (
        date.today() if data_source == "supabase" else snapshot.as_of.date()
    )
    report = analyze_robinhood_taxes(
        snapshot,
        rh_txs,
        constitution,
        tax_year=tax_year,
        as_of_date=effective_as_of,
        short_term_tax_rate_pct=st_rate,
        long_term_tax_rate_pct=lt_rate,
        prior_year_loss_carryforward_usd=carryforward,
    )
    if output_format == "json":
        print(report.model_dump_json(indent=2))
    else:
        print(format_tax_report_markdown(report))
    return 0


def _cmd_tax_switch_check(
    *,
    config_path: Path,
    samples_dir: Path,
    source: str,
    sell_symbol: str,
    buy_symbol: str,
    expected_annual_alpha_pct: Decimal,
    quantity: Decimal | None,
    current_price: Decimal | None,
    avg_cost: Decimal | None,
    holding_term: str | None,
    horizon_years: int | None,
    baseline_old_return_pct: Decimal,
    output_format: str,
    repo: SupabasePortfolioRepository | None = None,
) -> int:
    constitution = load_constitution(config_path)
    snapshot: PortfolioSnapshot | None = None
    rh_txs: list[Transaction] | None = None

    needs_snapshot = quantity is None or current_price is None or avg_cost is None
    if needs_snapshot or holding_term is None:
        active_repo = repo if repo is not None else _build_supabase_repo()
        active = set(constitution.confirmed_baseline.active_brokers)
        if source in {"auto", "supabase"} and active_repo is not None:
            persisted = active_repo.latest_snapshot(
                passed_only=True,
                active_brokers=sorted(active),
            )
            if persisted is not None:
                snapshot = persisted[1]
                if holding_term is None:
                    if hasattr(active_repo, "list_all_transactions"):
                        rh_txs = active_repo.list_all_transactions(broker="robinhood")
                    else:
                        rh_txs = active_repo.list_transactions(limit=5000)
            elif source == "supabase" and needs_snapshot:
                print(
                    "No valid persisted snapshot found in Supabase for active brokers.",
                    file=sys.stderr,
                )
                return 1
        elif source == "supabase" and needs_snapshot:
            print(
                "--source supabase requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY "
                "are not configured.",
                file=sys.stderr,
            )
            return 1

        if snapshot is None and source in {"auto", "csv"}:
            try:
                snapshot = _resolve_snapshot_for_cli(
                    constitution=constitution,
                    samples_dir=samples_dir,
                    source="csv",
                )
            except Exception:
                snapshot = None
        if rh_txs is None and holding_term is None and source in {"auto", "csv"}:
            tx_path = samples_dir / "robinhood_transactions_sample.csv"
            if tx_path.is_file():
                rh_txs = parse_robinhood_transactions_csv(tx_path)

    term_enum = HoldingTerm(holding_term) if holding_term else None
    try:
        result = evaluate_tax_switch(
            sell_symbol=sell_symbol,
            buy_symbol=buy_symbol,
            expected_annual_alpha_pct=expected_annual_alpha_pct,
            constitution=constitution,
            snapshot=snapshot,
            transactions=rh_txs,
            quantity=quantity,
            current_price=current_price,
            avg_cost=avg_cost,
            holding_term=term_enum,
            horizon_years=horizon_years,
            baseline_old_return_pct=baseline_old_return_pct,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if output_format == "json":
        print(result.model_dump_json(indent=2))
    else:
        print(format_tax_switch_markdown(result))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="invest-agent", description="Personal Investment Agent")
    subparsers = parser.add_subparsers(dest="command", required=True)

    val_parser = subparsers.add_parser(
        "validate-constitution", help="Validate IPS constitution YAML"
    )
    val_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/investment_constitution.yaml"),
    )

    upd_parser = subparsers.add_parser(
        "update-constitution", help="Update an IPS parameter with audit history"
    )
    upd_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/investment_constitution.yaml"),
    )
    upd_parser.add_argument("--param", required=True)
    upd_parser.add_argument("--value", required=True)
    upd_parser.add_argument(
        "--status",
        choices=[s.value for s in ParameterStatus],
        default=ParameterStatus.CONFIRMED.value,
    )
    upd_parser.add_argument("--blocking", action=argparse.BooleanOptionalAction, default=None)
    upd_parser.add_argument("--reason", default="")

    rec_parser = subparsers.add_parser("reconcile", help="Parse and reconcile broker CSV exports")
    rec_parser.add_argument("--fidelity-positions", type=Path, default=None)
    rec_parser.add_argument("--robinhood-positions", type=Path, default=None)
    rec_parser.add_argument("--fidelity-tx", type=Path, default=None)
    rec_parser.add_argument("--robinhood-tx", type=Path, default=None)
    rec_parser.add_argument("--as-of", type=date.fromisoformat, default=None)

    mcp_parser = subparsers.add_parser(
        "robinhood-readonly-mcp",
        help="Run a strictly read-only MCP stdio proxy in front of Robinhood MCP",
    )
    mcp_parser.add_argument(
        "--backend",
        choices=["robinhood-for-agents", "robinhood-mcp", "custom"],
        default="robinhood-for-agents",
    )
    mcp_parser.add_argument(
        "--mode",
        choices=["standard", "web"],
        default="standard",
    )
    mcp_parser.add_argument(
        "--upstream-cmd",
        nargs=argparse.REMAINDER,
        default=None,
    )

    subparsers.add_parser(
        "robinhood-login",
        help="Interactive terminal login for robin_stocks (caches session token only)",
    )

    sync_parser = subparsers.add_parser(
        "sync-robinhood",
        help="Pull read-only Robinhood holdings/transactions and persist to Supabase",
    )
    sync_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/investment_constitution.yaml"),
    )
    sync_parser.add_argument("--payload-json", type=Path, default=None)
    sync_parser.add_argument(
        "--backend",
        choices=["robinhood-for-agents", "robinhood-mcp", "robin-stocks", "custom"],
        default="robinhood-for-agents",
    )
    sync_parser.add_argument(
        "--mode",
        choices=["standard", "web"],
        default="standard",
    )
    sync_parser.add_argument("--upstream-cmd", nargs=argparse.REMAINDER, default=None)
    sync_parser.add_argument(
        "--save-supabase",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    sync_parser.add_argument("--live-prices", action="store_true")
    sync_parser.add_argument("--as-of", type=date.fromisoformat, default=None)

    snap_parser = subparsers.add_parser(
        "sync-snaptrade",
        help="Pull read-only Fidelity/broker holdings via snaptrade-cli and merge to Supabase",
    )
    snap_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/investment_constitution.yaml"),
    )
    snap_parser.add_argument(
        "--broker",
        default="fidelity,schwab",
        help=(
            "Broker institution filter (comma-separated, default: fidelity,schwab; "
            "use 'all' for every connected broker)."
        ),
    )
    snap_parser.add_argument(
        "--profile",
        default=None,
        help="Optional snaptrade-cli profile name (defaults to activeProfile in settings.json).",
    )
    snap_parser.add_argument(
        "--settings-file",
        type=Path,
        default=None,
        help="Optional path to snaptrade-cli settings.json (~/.config/snaptrade/settings.json).",
    )
    snap_parser.add_argument("--payload-json", type=Path, default=None)
    snap_parser.add_argument(
        "--save-supabase",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    snap_parser.add_argument("--live-prices", action="store_true")
    snap_parser.add_argument("--as-of", type=date.fromisoformat, default=None)

    demo_parser = subparsers.add_parser("demo", help="Run Phase 1 demo on sample CSVs")
    demo_parser.add_argument("--samples-dir", type=Path, default=Path("data/samples"))

    brief_parser = subparsers.add_parser(
        "daily-briefing", help="Run Phase 2 PDI + daily briefing pipeline"
    )
    brief_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/investment_constitution.yaml"),
    )
    brief_parser.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    brief_parser.add_argument(
        "--valuations",
        type=Path,
        default=None,
    )
    brief_parser.add_argument(
        "--source",
        choices=["auto", "csv", "supabase"],
        default="auto",
    )
    brief_parser.add_argument(
        "--live-prices",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    brief_parser.add_argument("--dry-run", action="store_true")
    brief_parser.add_argument("--as-of", type=date.fromisoformat, default=None)
    brief_parser.add_argument(
        "--knowledge-dir",
        type=Path,
        default=Path("knowledge"),
        help="Path to lean Compound Knowledge directory.",
    )
    brief_parser.add_argument(
        "--record-ledger",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Append deduplicated recommendations to knowledge/ledger/recommendations.jsonl.",
    )

    dash_parser = subparsers.add_parser(
        "sync-dashboard",
        help="Build structured portfolio tables and push to private Google Sheets Webhook",
    )
    dash_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/investment_constitution.yaml"),
    )
    dash_parser.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    dash_parser.add_argument("--valuations", type=Path, default=None)
    dash_parser.add_argument(
        "--source",
        choices=["auto", "csv", "supabase"],
        default="auto",
    )
    dash_parser.add_argument(
        "--live-prices",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    dash_parser.add_argument("--dry-run", action="store_true")
    dash_parser.add_argument("--as-of", type=date.fromisoformat, default=None)
    dash_parser.add_argument(
        "--knowledge-dir",
        type=Path,
        default=Path("knowledge"),
        help="Path to lean Compound Knowledge directory.",
    )
    dash_parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Optional local path to write the generated DashboardPayload JSON.",
    )

    chal_parser = subparsers.add_parser(
        "pre-trade-challenge", help="Run PRD §4.3 Pre-Trade Challenge"
    )
    chal_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/investment_constitution.yaml"),
    )
    chal_parser.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    chal_parser.add_argument(
        "--valuations",
        type=Path,
        default=Path("data/samples/valuations_sample.yaml"),
    )
    chal_parser.add_argument("--symbol", required=True)
    chal_parser.add_argument("--action", required=True)

    dec_parser = subparsers.add_parser(
        "record-decision", help="Record three-state decision to journal"
    )
    dec_parser.add_argument("--symbol", required=True)
    dec_parser.add_argument(
        "--state",
        required=True,
        choices=[s.value for s in DecisionState],
    )
    dec_parser.add_argument("--recommended-action", default="")
    dec_parser.add_argument("--price", type=Decimal, default=None)
    dec_parser.add_argument("--quantity", type=Decimal, default=None)
    dec_parser.add_argument("--reminder", default=None)
    dec_parser.add_argument("--reason", default=None)
    dec_parser.add_argument("--rec-id", default=None)
    dec_parser.add_argument("--rule-code", default=None)
    dec_parser.add_argument(
        "--category",
        choices=[c.value for c in RejectionCategory],
        default=None,
    )
    dec_parser.add_argument("--create-override", action="store_true")
    dec_parser.add_argument("--expires-at", type=date.fromisoformat, default=None)
    dec_parser.add_argument("--max-weight-pct", type=Decimal, default=None)
    dec_parser.add_argument("--price-below", type=Decimal, default=None)
    dec_parser.add_argument("--price-above", type=Decimal, default=None)
    dec_parser.add_argument("--knowledge-dir", type=Path, default=Path("knowledge"))
    dec_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/investment_constitution.yaml"),
    )
    dec_parser.add_argument("--as-of", type=date.fromisoformat, default=None)
    dec_parser.add_argument(
        "--journal",
        type=Path,
        default=Path("knowledge/ledger/decision_logs.jsonl"),
    )

    goal_p = subparsers.add_parser(
        "simulate-goal",
        help="Simulate 15-year $2M retirement goal trajectory and 3-lever sensitivity (PRD v1.5).",
    )
    goal_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    goal_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    goal_p.add_argument("--source", choices=["auto", "csv", "supabase"], default="auto")
    goal_p.add_argument("--initial-capital", type=Decimal, default=None)
    goal_p.add_argument("--target", type=Decimal, default=Decimal("2000000"))
    goal_p.add_argument("--years", type=int, default=15)
    goal_p.add_argument("--monthly-dca", type=Decimal, default=None)
    goal_p.add_argument("--step-up-pct", type=Decimal, default=Decimal("8.0"))
    goal_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    dca_p = subparsers.add_parser(
        "route-dca",
        help="Run Step A pure-deficit monthly DCA routing & 52W drawdown shield check.",
    )
    dca_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    dca_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    dca_p.add_argument("--source", choices=["auto", "csv", "supabase"], default="auto")
    dca_p.add_argument("--amount", type=Decimal, default=None)
    dca_p.add_argument("--offline", action="store_true")
    dca_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    shield_p = subparsers.add_parser(
        "macro-shield",
        help="Run minimalist 52W drawdown SGOV shield ladder (-15%% / -20%% / -25%%).",
    )
    shield_p.add_argument(
        "--config", type=Path, default=Path("config/investment_constitution.yaml")
    )
    shield_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    shield_p.add_argument("--source", choices=["auto", "csv", "supabase"], default="auto")
    shield_p.add_argument("--offline", action="store_true")
    shield_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    reb_p = subparsers.add_parser(
        "check-rebalance",
        help="Run Step A 5/25 threshold rebalancing & prohibited-asset check.",
    )
    reb_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    reb_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    reb_p.add_argument("--source", choices=["auto", "csv", "supabase"], default="auto")
    reb_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    alloc_p = subparsers.add_parser(
        "set-allocation",
        help="Switch active allocation preset or set custom sleeve weight overrides.",
    )
    alloc_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    alloc_p.add_argument("--preset", default=None)
    alloc_p.add_argument(
        "--override",
        action="append",
        default=[],
        help=(
            "Sleeve override as SYMBOL=PCT (repeatable, "
            "e.g. --override VOO=40 --override QQQM=15)."
        ),
    )
    alloc_p.add_argument("--clear-overrides", action="store_true")

    rp_p = subparsers.add_parser(
        "research-pack",
        help="Layer 1 PIT valuation, ROIC/ROE, SBC/buyback/share-count & guidance pack.",
    )
    rp_p.add_argument("ticker", help="Equity ticker symbol (e.g. MCD, MSFT, NVDA).")
    rp_p.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=None,
        help="Strict point-in-time cutoff date YYYY-MM-DD (default: today).",
    )
    rp_p.add_argument(
        "--window-start",
        default=None,
        help="Optional dynamic valuation window start quarter (e.g. 2021-Q1).",
    )
    rp_p.add_argument(
        "--format",
        choices=["json", "markdown"],
        default="json",
        dest="output_format",
    )

    sf_p = subparsers.add_parser(
        "slice-filing",
        help="Layer 1 SEC EDGAR 10-K/10-Q/8-K on-demand section slicer with local cache.",
    )
    sf_p.add_argument("ticker", help="Equity ticker symbol (e.g. MCD, MSFT).")
    sf_p.add_argument(
        "--form",
        default="10-K",
        choices=["10-K", "10-Q", "8-K"],
        help="SEC filing form type (default: 10-K).",
    )
    sf_p.add_argument(
        "--sections",
        default="item1,item1a,item7,segments",
        help="Comma-separated sections: item1,item1a,item7,segments,guidance.",
    )
    sf_p.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=None,
        help="Strict point-in-time cutoff date YYYY-MM-DD (default: today).",
    )
    sf_p.add_argument(
        "--max-chars",
        type=int,
        default=6000,
        help="Maximum character budget per section (default: 6000).",
    )

    vd_p = subparsers.add_parser(
        "validate-dossiers",
        help="Validate all knowledge/dossiers/*.md files against the strict Frontmatter contract.",
    )
    vd_p.add_argument("--knowledge-dir", type=Path, default=Path("knowledge"))

    tax_p = subparsers.add_parser(
        "tax-report",
        help="Compute Robinhood YTD realized sales, wash sales, and tax-saving action plan.",
    )
    tax_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    tax_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    tax_p.add_argument("--source", choices=["auto", "csv", "supabase"], default="auto")
    tax_p.add_argument("--year", type=int, default=None, dest="tax_year")
    tax_p.add_argument("--as-of", type=date.fromisoformat, default=None)
    tax_p.add_argument("--robinhood-tx", type=Path, default=None)
    tax_p.add_argument("--st-rate", type=Decimal, default=None)
    tax_p.add_argument("--lt-rate", type=Decimal, default=None)
    tax_p.add_argument("--carryforward", type=Decimal, default=None)
    tax_p.add_argument(
        "--live-prices",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    tax_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    tsw_p = subparsers.add_parser(
        "tax-switch-check",
        help="Evaluate CA Taxable after-tax breakeven hurdle for switching holdings (PRD v1.8).",
    )
    tsw_p.add_argument("--sell", required=True, dest="sell_symbol")
    tsw_p.add_argument("--buy", required=True, dest="buy_symbol")
    tsw_p.add_argument("--alpha", required=True, type=Decimal, dest="expected_alpha")
    tsw_p.add_argument("--qty", type=Decimal, default=None, dest="quantity")
    tsw_p.add_argument("--price", type=Decimal, default=None, dest="current_price")
    tsw_p.add_argument("--avg-cost", type=Decimal, default=None, dest="avg_cost")
    tsw_p.add_argument(
        "--holding-term",
        choices=["short_term", "long_term"],
        default=None,
        dest="holding_term",
    )
    tsw_p.add_argument("--horizon", type=int, default=None, dest="horizon_years")
    tsw_p.add_argument(
        "--old-return",
        type=Decimal,
        default=Decimal("8.0"),
        dest="baseline_old_return",
    )
    tsw_p.add_argument("--source", choices=["auto", "csv", "supabase"], default="auto")
    tsw_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    tsw_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    tsw_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    ip_p = subparsers.add_parser(
        "industry-pulse",
        help="Generate a free-source 1-page industry trend scan (purely advisory, PRD v1.8).",
    )
    ip_p.add_argument("etf", help="Sector/industry ETF proxy ticker (e.g. XLY, SMH, IGV).")
    ip_p.add_argument(
        "--peers",
        default="",
        help="Comma-separated leader tickers for peer fundamentals & EPS revisions.",
    )
    ip_p.add_argument("--benchmark", default="VOO")
    ip_p.add_argument("--as-of", type=date.fromisoformat, default=None)
    ip_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    return parser


def _resolve_snapshot_for_cli(
    *,
    constitution: InvestmentConstitution,
    samples_dir: Path,
    source: str,
) -> PortfolioSnapshot:
    active = set(constitution.confirmed_baseline.active_brokers)
    if source in {"auto", "supabase"}:
        repo = _build_supabase_repo()
        if repo is not None:
            persisted = repo.latest_snapshot(passed_only=True, active_brokers=sorted(active))
            if persisted is not None:
                return persisted[1]
            if source == "supabase":
                raise RuntimeError("No valid persisted snapshot found in Supabase.")
        elif source == "supabase":
            raise RuntimeError(
                "--source supabase requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY "
                "are not configured."
            )

    fid_pos = samples_dir / "fidelity_positions_sample.csv" if "fidelity" in active else None
    fid_tx = samples_dir / "fidelity_transactions_sample.csv" if "fidelity" in active else None
    if "robinhood" in active:
        rh_110k = samples_dir / "robinhood_110k_sample.csv"
        rh_pos = rh_110k if rh_110k.exists() else samples_dir / "robinhood_positions_sample.csv"
        rh_tx = samples_dir / "robinhood_transactions_sample.csv"
    else:
        rh_pos = None
        rh_tx = None
    snapshot, _ = _build_snapshot_from_inputs(
        fidelity_positions=fid_pos,
        robinhood_positions=rh_pos,
        fidelity_tx=fid_tx,
        robinhood_tx=rh_tx,
        as_of_date=date(2026, 11, 27),
    )
    return snapshot


def _cmd_route_dca(
    *,
    config_path: Path,
    samples_dir: Path,
    source: str,
    amount: Decimal | None,
    offline: bool,
    output_format: str,
    benchmark_snapshot: BenchmarkDrawdownSnapshot | None = None,
) -> int:
    constitution = load_constitution(config_path)
    snapshot = _resolve_snapshot_for_cli(
        constitution=constitution,
        samples_dir=samples_dir,
        source=source,
    )
    bench_sym = (
        constitution.allocation_strategy.shield_deployment.benchmark_symbol
        if constitution.allocation_strategy is not None
        else "VOO"
    )
    effective_bench = benchmark_snapshot or _build_benchmark_drawdown(
        bench_sym,
        as_of=snapshot.as_of,
        offline=offline,
    )
    dca_plan = route_monthly_dca(
        snapshot,
        constitution,
        amount_usd=amount,
        benchmark=effective_bench,
    )
    rebalance = check_rebalance_5_25(snapshot, constitution)
    if output_format == "json":
        print(dca_plan.model_dump_json(indent=2))
    else:
        print(format_strategy_markdown(dca_plan, rebalance))
    return 0


def _cmd_macro_shield(
    *,
    config_path: Path,
    samples_dir: Path,
    source: str,
    offline: bool,
    output_format: str,
    benchmark_snapshot: BenchmarkDrawdownSnapshot | None = None,
) -> int:
    constitution = load_constitution(config_path)
    snapshot = _resolve_snapshot_for_cli(
        constitution=constitution,
        samples_dir=samples_dir,
        source=source,
    )
    bench_sym = (
        constitution.allocation_strategy.shield_deployment.benchmark_symbol
        if constitution.allocation_strategy is not None
        else "VOO"
    )
    effective_bench = benchmark_snapshot or _build_benchmark_drawdown(
        bench_sym,
        as_of=snapshot.as_of,
        offline=offline,
    )
    shield_plan = evaluate_shield_deployment(
        snapshot,
        constitution,
        effective_bench,
    )
    if output_format == "json":
        print(shield_plan.model_dump_json(indent=2))
    else:
        print(format_shield_markdown(shield_plan))
    return 0


def _cmd_check_rebalance(
    *,
    config_path: Path,
    samples_dir: Path,
    source: str,
    output_format: str,
) -> int:
    constitution = load_constitution(config_path)
    snapshot = _resolve_snapshot_for_cli(
        constitution=constitution,
        samples_dir=samples_dir,
        source=source,
    )
    rebalance = check_rebalance_5_25(snapshot, constitution)
    if output_format == "json":
        print(rebalance.model_dump_json(indent=2))
    else:
        dca_plan = route_monthly_dca(snapshot, constitution)
        print(format_strategy_markdown(dca_plan, rebalance))
    return 0


def _cmd_set_allocation(
    *,
    config_path: Path,
    preset: str | None,
    overrides: list[str],
    clear_overrides: bool,
) -> int:
    constitution = load_constitution(config_path)
    if constitution.allocation_strategy is None:
        raise ValueError("allocation_strategy is not configured in constitution YAML.")
    strat = constitution.allocation_strategy
    if preset:
        strat.active_preset = preset
    if clear_overrides:
        strat.custom_overrides = {}
    for item in overrides:
        if "=" not in item:
            raise ValueError(f"Invalid --override '{item}': expected SYMBOL=PCT.")
        sym, pct_str = item.split("=", 1)
        strat.custom_overrides[sym.strip().upper()] = Decimal(pct_str.strip())

    # Validate sum == 100% and cash floor before saving
    validated = constitution.model_validate(constitution.model_dump())
    save_constitution(validated, config_path)
    resolved = validated.allocation_strategy.resolved_sleeves()  # type: ignore[union-attr]
    print(
        json.dumps(
            {
                "active_preset": validated.allocation_strategy.active_preset,  # type: ignore[union-attr]
                "custom_overrides": {
                    k: str(v) for k, v in validated.allocation_strategy.custom_overrides.items()  # type: ignore[union-attr]
                },
                "resolved_weights_pct": {k: str(s.target_pct) for k, s in resolved.items()},
                "status": "VALID",
            },
            indent=2,
        )
    )
    return 0


def _load_dotenv_if_present(dotenv_path: Path = Path(".env")) -> None:
    """Populate unset environment variables from a local .env file if it exists."""
    if os.environ.get("PYTEST_CURRENT_TEST") or not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


def main(argv: list[str] | None = None) -> int:
    _load_dotenv_if_present()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "validate-constitution":
        return _cmd_validate_constitution(args.config)
    if args.command == "update-constitution":
        return _cmd_update_constitution(
            config_path=args.config,
            param_name=args.param,
            raw_value=args.value,
            status_str=args.status,
            blocking=args.blocking,
            reason=args.reason,
        )
    if args.command == "reconcile":
        return _cmd_reconcile(
            fidelity_positions=args.fidelity_positions,
            robinhood_positions=args.robinhood_positions,
            fidelity_tx=args.fidelity_tx,
            robinhood_tx=args.robinhood_tx,
            as_of_date=args.as_of,
        )
    if args.command == "robinhood-readonly-mcp":
        return _cmd_robinhood_readonly_mcp(
            backend=args.backend,
            mode=args.mode,
            upstream_cmd=args.upstream_cmd,
        )
    if args.command == "robinhood-login":
        interactive_login()
        print(
            json.dumps(
                {
                    "status": "AUTHENTICATED",
                    "message": "Robinhood session token cached locally (no password stored).",
                },
                indent=2,
            )
        )
        return 0
    if args.command == "sync-robinhood":
        return _cmd_sync_robinhood(
            config_path=args.config,
            payload_json=args.payload_json,
            backend=args.backend,
            mode=args.mode,
            upstream_cmd=args.upstream_cmd,
            save_supabase=args.save_supabase,
            live_prices=args.live_prices,
            as_of_date=args.as_of,
        )
    if args.command == "sync-snaptrade":
        return _cmd_sync_snaptrade(
            config_path=args.config,
            broker_filter=args.broker,
            profile_name=args.profile,
            settings_file=args.settings_file,
            payload_json=args.payload_json,
            save_supabase=args.save_supabase,
            live_prices=args.live_prices,
            as_of_date=args.as_of,
        )
    if args.command == "demo":
        samples: Path = args.samples_dir
        return _cmd_reconcile(
            fidelity_positions=samples / "fidelity_positions_sample.csv",
            robinhood_positions=samples / "robinhood_positions_sample.csv",
            fidelity_tx=samples / "fidelity_transactions_sample.csv",
            robinhood_tx=samples / "robinhood_transactions_sample.csv",
            as_of_date=date(2026, 11, 27),
        )
    if args.command == "daily-briefing":
        return _cmd_daily_briefing(
            config_path=args.config,
            samples_dir=args.samples_dir,
            valuations_path=args.valuations,
            dry_run=args.dry_run,
            as_of_date=args.as_of,
            source=args.source,
            live_prices=args.live_prices,
            knowledge_dir=args.knowledge_dir,
        )
    if args.command == "sync-dashboard":
        return _cmd_sync_dashboard(
            config_path=args.config,
            samples_dir=args.samples_dir,
            valuations_path=args.valuations,
            dry_run=args.dry_run,
            as_of_date=args.as_of,
            source=args.source,
            live_prices=args.live_prices,
            knowledge_dir=args.knowledge_dir,
            output_json=args.output_json,
        )
    if args.command == "pre-trade-challenge":
        return _cmd_pre_trade_challenge(
            config_path=args.config,
            samples_dir=args.samples_dir,
            valuations_path=args.valuations,
            symbol=args.symbol,
            proposed_action=args.action,
        )
    if args.command == "record-decision":
        return _cmd_record_decision(
            symbol=args.symbol,
            state=DecisionState(args.state),
            recommended_action=args.recommended_action,
            price=args.price,
            quantity=args.quantity,
            reminder=args.reminder,
            reason=args.reason,
            journal_path=args.journal,
            rec_id=args.rec_id,
            rule_code=args.rule_code,
            category=args.category,
            create_override=args.create_override,
            expires_at=args.expires_at,
            max_weight_pct=args.max_weight_pct,
            price_below=args.price_below,
            price_above=args.price_above,
            knowledge_dir=args.knowledge_dir,
            config_path=args.config,
            as_of_date=args.as_of,
        )
    if args.command == "simulate-goal":
        return _cmd_simulate_goal(
            config_path=args.config,
            samples_dir=args.samples_dir,
            source=args.source,
            initial_capital=args.initial_capital,
            target_usd=args.target,
            horizon_years=args.years,
            monthly_dca=args.monthly_dca,
            step_up_pct=args.step_up_pct,
            output_format=args.output_format,
        )
    if args.command == "route-dca":
        return _cmd_route_dca(
            config_path=args.config,
            samples_dir=args.samples_dir,
            source=args.source,
            amount=args.amount,
            offline=args.offline,
            output_format=args.output_format,
        )
    if args.command == "macro-shield":
        return _cmd_macro_shield(
            config_path=args.config,
            samples_dir=args.samples_dir,
            source=args.source,
            offline=args.offline,
            output_format=args.output_format,
        )
    if args.command == "check-rebalance":
        return _cmd_check_rebalance(
            config_path=args.config,
            samples_dir=args.samples_dir,
            source=args.source,
            output_format=args.output_format,
        )
    if args.command == "set-allocation":
        return _cmd_set_allocation(
            config_path=args.config,
            preset=args.preset,
            overrides=args.override,
            clear_overrides=args.clear_overrides,
        )
    if args.command == "research-pack":
        from investment_agent.research import (
            fetch_and_build_research_pack,
            format_research_pack_markdown,
        )

        pack = fetch_and_build_research_pack(
            args.ticker,
            as_of=args.as_of,
            window_start=args.window_start,
        )
        if args.output_format == "markdown":
            print(format_research_pack_markdown(pack))
        else:
            print(pack.model_dump_json(indent=2))
        return 0
    if args.command == "slice-filing":
        from investment_agent.research import SecFilingSlicer

        sections = [s.strip() for s in args.sections.split(",") if s.strip()]
        slicer = SecFilingSlicer()
        result = slicer.fetch_and_slice(
            args.ticker,
            form_type=args.form,
            sections=sections,
            as_of=args.as_of,
            max_chars_per_section=args.max_chars,
        )
        print(result.model_dump_json(indent=2))
        return 0
    if args.command == "validate-dossiers":
        store = KnowledgeStore(args.knowledge_dir)
        errors_by_file, warnings_by_file = store.validate_all_dossiers_with_warnings()
        industry_errors = store.validate_all_industries()
        dossiers = store.load_dossiers()
        industries = store.load_industries()
        has_blocking = bool(errors_by_file or industry_errors)
        payload = {
            "status": "INVALID" if has_blocking else "VALID",
            "dossiers_checked": len(dossiers),
            "industries_checked": len(industries),
            "errors": errors_by_file,
            "industry_errors": industry_errors,
            "warnings": warnings_by_file,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 1 if has_blocking else 0
    if args.command == "tax-report":
        return _cmd_tax_report(
            config_path=args.config,
            samples_dir=args.samples_dir,
            source=args.source,
            tax_year=args.tax_year,
            as_of_date=args.as_of,
            robinhood_tx=args.robinhood_tx,
            st_rate=args.st_rate,
            lt_rate=args.lt_rate,
            carryforward=args.carryforward,
            live_prices=args.live_prices,
            output_format=args.output_format,
        )
    if args.command == "tax-switch-check":
        return _cmd_tax_switch_check(
            config_path=args.config,
            samples_dir=args.samples_dir,
            source=args.source,
            sell_symbol=args.sell_symbol,
            buy_symbol=args.buy_symbol,
            expected_annual_alpha_pct=args.expected_alpha,
            quantity=args.quantity,
            current_price=args.current_price,
            avg_cost=args.avg_cost,
            holding_term=args.holding_term,
            horizon_years=args.horizon_years,
            baseline_old_return_pct=args.baseline_old_return,
            output_format=args.output_format,
        )
    if args.command == "industry-pulse":
        from investment_agent.research import (
            build_industry_pulse,
            format_industry_pulse_markdown,
        )

        peers = [p.strip().upper() for p in args.peers.split(",") if p.strip()]
        report = build_industry_pulse(
            args.etf,
            peers,
            benchmark_symbol=args.benchmark,
            as_of=args.as_of,
        )
        if args.output_format == "markdown":
            print(format_industry_pulse_markdown(report))
        else:
            print(report.model_dump_json(indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
