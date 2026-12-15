"""Command-line entry point for Phase 0, Phase 1, and Phase 2 workflows."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from investment_agent.briefing.email_sender import EmailConfig, send_briefing_email
from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.config.constitution import (
    InvestmentConstitution,
    ParameterStatus,
    load_constitution,
    save_constitution,
)
from investment_agent.data_sources.diagnostics_provider import build_default_offline_provider
from investment_agent.data_sources.macro_signals import (
    LiveMacroSignalsProvider,
    MacroSignalsProvider,
    build_default_offline_macro_provider,
)
from investment_agent.data_sources.market_data import (
    MarketDataProvider,
    YFinanceMarketDataProvider,
)
from investment_agent.data_sources.sec_edgar import FundamentalSummary, SecEdgarClient
from investment_agent.decisions.challenge import generate_pre_trade_challenge
from investment_agent.decisions.journal import (
    DecisionLog,
    DecisionState,
    JsonlDecisionJournal,
)
from investment_agent.diagnostics import format_diagnostics_markdown, run_diagnostics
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
from investment_agent.ingestion.transfers import detect_internal_transfers
from investment_agent.knowledge import (
    InvalidationTriggers,
    KnowledgeStore,
    OverrideScope,
    RecommendationLedgerEntry,
    RejectionCategory,
    ScopedOverride,
    build_knowledge_context,
    detect_patterns,
    evaluate_outcomes,
    format_knowledge_status_markdown,
    format_outcomes_markdown,
    format_patterns_markdown,
    get_knowledge_status,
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
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import FundamentalsStatus, ThesisRecord, ValuationAnchor
from investment_agent.portfolio.snapshot import (
    build_portfolio_snapshot,
    refresh_snapshot_with_market_prices,
)
from investment_agent.storage.repository import SupabaseConfig
from investment_agent.storage.supabase_repo import SupabasePortfolioRepository
from investment_agent.strategy import (
    check_rebalance_5_25,
    evaluate_shield_deployment,
    format_shield_markdown,
    format_strategy_markdown,
    route_monthly_dca,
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

    active_repo = repo
    if active_repo is None and save_supabase is not False:
        active_repo = _build_supabase_repo()
    should_save = (save_supabase is True) or (save_supabase is None and active_repo is not None)
    if save_supabase is True and active_repo is None:
        raise ValueError(
            "--save-supabase requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY are not set."
        )

    snapshot_id: int | None = None
    inserted_txs = 0
    if should_save and active_repo is not None:
        active_repo.upsert_accounts(accounts)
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
                "net_liquidation_value": str(snapshot.net_liquidation_value),
                "invested_value": str(snapshot.invested_value),
                "total_cash": str(snapshot.total_cash),
                "transactions_parsed": len(transfers.transactions),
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


def _extract_benchmark_pe(diagnostics: Any, benchmark_symbol: str) -> Decimal | None:
    if diagnostics is None:
        return None
    target = benchmark_symbol.upper()
    for item in diagnostics.diagnostics:
        if item.symbol.upper() == target:
            pe = item.valuation.trailing_pe or item.valuation.forward_pe
            if pe is not None and pe > 0:
                return Decimal(str(round(float(pe), 2)))
    return None


def _cmd_daily_briefing(
    *,
    config_path: Path,
    samples_dir: Path,
    valuations_path: Path | None,
    dry_run: bool,
    as_of_date: date | None,
    source: str = "auto",
    live_prices: bool | None = None,
    cape_override: Decimal | None = None,
    knowledge_dir: Path = Path("knowledge"),
    record_ledger: bool | None = None,
    market_provider: MarketDataProvider | None = None,
    macro_provider: MacroSignalsProvider | None = None,
    edgar_client: SecEdgarClient | None = None,
    repo: SupabasePortfolioRepository | None = None,
) -> int:
    constitution = load_constitution(config_path)
    active = set(constitution.confirmed_baseline.active_brokers)
    active_repo = repo if repo is not None else _build_supabase_repo()
    store = KnowledgeStore(knowledge_dir)
    should_record_ledger = (not dry_run) if record_ledger is None else record_ledger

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
    if use_live_prices and snapshot.positions:
        provider = market_provider or YFinanceMarketDataProvider()
        symbols = sorted({pos.symbol for pos in snapshot.positions})
        fetched_prices = provider.fetch_latest_prices(symbols)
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
        )
        if active_repo is not None and fetched_prices:
            active_repo.save_market_prices(fetched_prices)

    portfolio_syms = [agg.symbol for agg in snapshot.aggregated_positions]
    diag_provider = None if use_live_prices else build_default_offline_provider()
    diagnostics = run_diagnostics(
        portfolio_symbols=portfolio_syms,
        provider=diag_provider,
        as_of=snapshot.as_of,
        calibration=constitution.engine_calibration,
    )

    dca_plan = None
    rebalance_report = None
    if constitution.allocation_strategy is not None:
        bench_sym = constitution.allocation_strategy.shield_deployment.benchmark_symbol
        active_macro_provider = macro_provider or (
            LiveMacroSignalsProvider()
            if use_live_prices
            else build_default_offline_macro_provider()
        )
        macro_signals = active_macro_provider.fetch_macro_signals(
            benchmark_symbol=bench_sym,
            cape_override=cape_override,
            fallback_pe=_extract_benchmark_pe(diagnostics, bench_sym),
            as_of=snapshot.as_of,
        )
        dca_plan = route_monthly_dca(
            snapshot,
            constitution,
            diagnostics=diagnostics,
            macro_signals=macro_signals,
        )
        rebalance_report = check_rebalance_5_25(snapshot, constitution)

    active_edgar = (
        edgar_client
        if edgar_client is not None
        else (SecEdgarClient() if use_live_prices else None)
    )
    fundamentals_by_symbol = _fetch_equity_fundamentals(snapshot, active_edgar)
    overrides = store.load_overrides()

    pdi_result = evaluate_portfolio_decisions(
        snapshot,
        constitution,
        theses=theses,
        valuations=valuations,
        sector_by_symbol=sectors,
        diagnostics=diagnostics,
        fundamentals_by_symbol=fundamentals_by_symbol or None,
        overrides=overrides,
    )
    if active_repo is not None and snapshot_id is not None and pdi_result.recommendations:
        active_repo.save_recommendations(snapshot_id, pdi_result.recommendations)

    if should_record_ledger and pdi_result.recommendations and not pdi_result.blocked_by_dq:
        diag_by_sym = {d.symbol.upper(): d for d in diagnostics.diagnostics}
        bench_sym = (
            constitution.allocation_strategy.shield_deployment.benchmark_symbol
            if constitution.allocation_strategy is not None
            else "VOO"
        )
        bench_diag = diag_by_sym.get(bench_sym.upper())
        bench_price = bench_diag.valuation.current_price if bench_diag is not None else None
        as_of_d = snapshot.as_of.date()
        ledger_entries = [
            RecommendationLedgerEntry(
                rec_id=f"{as_of_d.isoformat()}:{rec.symbol.upper()}",
                as_of_date=as_of_d,
                symbol=rec.symbol.upper(),
                action=rec.action.value,
                resolution_priority=rec.resolution_priority.value,
                rule_code=rec.rule_code,
                price_at_rec=rec.current_price,
                benchmark_symbol=bench_sym.upper(),
                benchmark_price_at_rec=bench_price,
                margin_of_safety_pct=rec.margin_of_safety_pct,
                valuation_regime=(
                    diag_by_sym[rec.symbol.upper()].valuation.valuation_regime.value
                    if rec.symbol.upper() in diag_by_sym
                    else ""
                ),
                technical_regime=(
                    diag_by_sym[rec.symbol.upper()].technicals.technical_regime.value
                    if rec.symbol.upper() in diag_by_sym
                    else ""
                ),
                confidence=rec.confidence.value,
                conflict_note=rec.conflict_resolution_note,
            )
            for rec in pdi_result.recommendations
        ]
        store.append_recommendations(ledger_entries)

    previous_nlv: Decimal | None = None
    previous_as_of: datetime | None = None
    deferred_decisions: list[DecisionLog] = []

    if active_repo is not None:
        import contextlib

        with contextlib.suppress(Exception):
            hist_rows = active_repo.list_snapshot_history(limit=10, passed_only=False)
            for row in reversed(hist_rows):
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

    briefing = generate_daily_briefing(
        snapshot,
        pdi_result,
        constitution,
        diagnostics=diagnostics,
        dca_plan=dca_plan,
        rebalance_report=rebalance_report,
        previous_nlv=previous_nlv,
        previous_as_of=previous_as_of,
        deferred_decisions=deferred_decisions,
        knowledge_context=knowledge_context,
    )

    email_sent = send_briefing_email(briefing, EmailConfig.from_env(), dry_run=dry_run)
    shield_plan = dca_plan.shield_plan if dca_plan is not None else None
    print(
        json.dumps(
            {
                "data_source": data_source,
                "active_brokers": sorted(active),
                "broker_basis_dates": snapshot.broker_basis_dates,
                "net_liquidation_value": str(snapshot.net_liquidation_value),
                "dq_status": snapshot.dq_report.status.value,
                "is_no_action": briefing.is_no_action,
                "subject": briefing.subject,
                "email_sent": email_sent,
                "dca_routing": (
                    [
                        {"symbol": ln.symbol, "allocated_usd": str(ln.allocated_usd)}
                        for ln in dca_plan.lines
                    ]
                    if dca_plan is not None
                    else []
                ),
                "macro_shield": (
                    {
                        "regime": shield_plan.regime.value,
                        "baa10y_spread_pct": (
                            str(shield_plan.macro_signals.baa10y_spread_pct)
                            if shield_plan.macro_signals.baa10y_spread_pct is not None
                            else None
                        ),
                        "vix": (
                            str(shield_plan.macro_signals.vix)
                            if shield_plan.macro_signals.vix is not None
                            else None
                        ),
                        "benchmark_drawdown_pct": (
                            str(shield_plan.macro_signals.benchmark_drawdown_pct)
                            if shield_plan.macro_signals.benchmark_drawdown_pct is not None
                            else None
                        ),
                        "ecy_pct": (
                            str(shield_plan.macro_signals.ecy_pct)
                            if shield_plan.macro_signals.ecy_pct is not None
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
                    rebalance_report.needs_rebalance if rebalance_report is not None else False
                ),
                "recommendations": [
                    {
                        "symbol": r.symbol,
                        "action": r.action.value,
                        "priority": r.resolution_priority.value,
                        "rule_code": r.rule_code,
                        "fundamentals_status": r.fundamentals_status.value,
                        "assumptions_stale": r.assumptions_stale,
                        "active_override_id": r.active_override_id,
                        "weight_pct": str(r.portfolio_weight_pct),
                        "conflict_note": r.conflict_resolution_note,
                    }
                    for r in pdi_result.recommendations
                ],
                "review_triggers": [t.message for t in knowledge_context.review_triggers],
                "active_overrides": [
                    {
                        "override_id": ov.override_id,
                        "symbol": ov.symbol,
                        "days_remaining": ov.days_remaining,
                    }
                    for ov in knowledge_context.active_overrides
                ],
                "ips_warnings": pdi_result.ips_warnings,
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


def _cmd_knowledge_status(
    *,
    knowledge_dir: Path,
    config_path: Path,
    as_of_date: date | None,
    output_format: str,
) -> int:
    constitution = load_constitution(config_path)
    store = KnowledgeStore(knowledge_dir)
    summary = get_knowledge_status(store, constitution, as_of_date=as_of_date)
    if output_format == "json":
        print(summary.model_dump_json(indent=2))
    else:
        print(format_knowledge_status_markdown(summary))
    return 0


def _cmd_review_outcomes(
    *,
    knowledge_dir: Path,
    config_path: Path,
    as_of_date: date | None,
    offline: bool,
    output_format: str,
    market_provider: MarketDataProvider | None = None,
) -> int:
    constitution = load_constitution(config_path)
    store = KnowledgeStore(knowledge_dir)
    created = evaluate_outcomes(
        store,
        constitution,
        market_provider=market_provider,
        as_of_date=as_of_date,
        offline=offline,
    )
    if output_format == "json":
        print(json.dumps([r.model_dump(mode="json") for r in created], indent=2))
    else:
        total = len(store.load_outcomes())
        print(format_outcomes_markdown(created, total_count=total))
    return 0


def _cmd_detect_patterns(
    *,
    knowledge_dir: Path,
    config_path: Path,
    as_of_date: date | None,
    output_format: str,
) -> int:
    constitution = load_constitution(config_path)
    store = KnowledgeStore(knowledge_dir)
    report = detect_patterns(store, constitution, as_of_date=as_of_date)
    if output_format == "json":
        print(report.model_dump_json(indent=2))
    else:
        print(format_patterns_markdown(report))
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
        "--cape",
        type=Decimal,
        default=None,
        help="Optional explicit Shiller CAPE override for ECY calculation.",
    )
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

    ks_p = subparsers.add_parser(
        "knowledge-status",
        help="Inspect Compound Knowledge health, overrides, and pending review triggers.",
    )
    ks_p.add_argument("--knowledge-dir", type=Path, default=Path("knowledge"))
    ks_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    ks_p.add_argument("--as-of", type=date.fromisoformat, default=None)
    ks_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    ro_p = subparsers.add_parser(
        "review-outcomes",
        help="Backfill 30/90/180-day quantitative attribution for historical recommendations.",
    )
    ro_p.add_argument("--knowledge-dir", type=Path, default=Path("knowledge"))
    ro_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    ro_p.add_argument("--as-of", type=date.fromisoformat, default=None)
    ro_p.add_argument("--offline", action="store_true")
    ro_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    dp_p = subparsers.add_parser(
        "detect-patterns",
        help="Detect repeated rejections, outcome bias, and weekly co-creation topics.",
    )
    dp_p.add_argument("--knowledge-dir", type=Path, default=Path("knowledge"))
    dp_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    dp_p.add_argument("--as-of", type=date.fromisoformat, default=None)
    dp_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    diag_p = subparsers.add_parser(
        "diagnose",
        help="Run PRD v1.3 §9 valuation multiples & multi-timeframe regime diagnostics.",
    )
    diag_p.add_argument(
        "--symbols",
        nargs="+",
        default=None,
        help="Tickers to diagnose (defaults to VOO QQQM SCHD).",
    )
    diag_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )
    diag_p.add_argument(
        "--offline",
        action="store_true",
        help="Use deterministic offline sample data instead of live market APIs.",
    )

    dca_p = subparsers.add_parser(
        "route-dca",
        help="Run Step A deterministic monthly DCA routing & Scheme 5+3 shield check.",
    )
    dca_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    dca_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    dca_p.add_argument("--source", choices=["auto", "csv", "supabase"], default="auto")
    dca_p.add_argument("--amount", type=Decimal, default=None)
    dca_p.add_argument("--offline", action="store_true")
    dca_p.add_argument(
        "--cape",
        type=Decimal,
        default=None,
        help="Optional explicit Shiller CAPE override for ECY calculation.",
    )
    dca_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    shield_p = subparsers.add_parser(
        "macro-shield",
        help="Run Scheme 5+3 Tri-Factor SGOV Shield thermometer (ECY + BAA10Y + VIX/DD).",
    )
    shield_p.add_argument(
        "--config", type=Path, default=Path("config/investment_constitution.yaml")
    )
    shield_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    shield_p.add_argument("--source", choices=["auto", "csv", "supabase"], default="auto")
    shield_p.add_argument("--offline", action="store_true")
    shield_p.add_argument(
        "--cape",
        type=Decimal,
        default=None,
        help="Optional explicit Shiller CAPE override for ECY calculation.",
    )
    shield_p.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        dest="output_format",
    )

    reb_p = subparsers.add_parser(
        "check-rebalance",
        help="Run Step A 5/25 threshold rebalancing & prohibited-asset check (PRD v1.4 §5.2).",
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

    serve_p = subparsers.add_parser(
        "serve",
        help="Start the Phase 2 stateless FastAPI REST API server (default 127.0.0.1:8000).",
    )
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8000)
    serve_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    serve_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    serve_p.add_argument("--valuations", type=Path, default=None)
    serve_p.add_argument("--journal", type=Path, default=Path("data/imports/decision_logs.jsonl"))

    dash_p = subparsers.add_parser(
        "dashboard",
        help=(
            "Launch the Phase 2 Streamlit interactive Dashboard "
            "(auto-starts local FastAPI API unless --api-url is set)."
        ),
    )
    dash_p.add_argument("--host", default="127.0.0.1")
    dash_p.add_argument("--port", type=int, default=8501)
    dash_p.add_argument("--api-port", type=int, default=8000)
    dash_p.add_argument(
        "--api-url",
        default=None,
        help="Connect to an already running FastAPI server instead of spawning one.",
    )
    dash_p.add_argument("--config", type=Path, default=Path("config/investment_constitution.yaml"))
    dash_p.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    dash_p.add_argument("--valuations", type=Path, default=None)
    dash_p.add_argument("--journal", type=Path, default=Path("data/imports/decision_logs.jsonl"))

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


def _cmd_diagnose(
    *,
    symbols: list[str] | None,
    output_format: str,
    offline: bool,
) -> int:
    provider = build_default_offline_provider() if offline else None
    report = run_diagnostics(symbols=symbols, provider=provider)
    if output_format == "json":
        print(report.model_dump_json(indent=2))
    else:
        print(format_diagnostics_markdown(report))
    return 0


def _cmd_route_dca(
    *,
    config_path: Path,
    samples_dir: Path,
    source: str,
    amount: Decimal | None,
    offline: bool,
    output_format: str,
    cape_override: Decimal | None = None,
    macro_provider: MacroSignalsProvider | None = None,
) -> int:
    constitution = load_constitution(config_path)
    snapshot = _resolve_snapshot_for_cli(
        constitution=constitution,
        samples_dir=samples_dir,
        source=source,
    )
    diag_provider = build_default_offline_provider() if offline else None
    core_syms = (
        [
            k
            for k, s in constitution.allocation_strategy.resolved_sleeves().items()
            if s.dca_eligible
        ]
        if constitution.allocation_strategy is not None
        else None
    )
    diagnostics = run_diagnostics(
        symbols=core_syms,
        provider=diag_provider,
        as_of=snapshot.as_of,
    )
    bench_sym = (
        constitution.allocation_strategy.shield_deployment.benchmark_symbol
        if constitution.allocation_strategy is not None
        else "VOO"
    )
    active_macro_provider = macro_provider or (
        build_default_offline_macro_provider() if offline else LiveMacroSignalsProvider()
    )
    macro_signals = active_macro_provider.fetch_macro_signals(
        benchmark_symbol=bench_sym,
        cape_override=cape_override,
        fallback_pe=_extract_benchmark_pe(diagnostics, bench_sym),
        as_of=snapshot.as_of,
    )
    dca_plan = route_monthly_dca(
        snapshot,
        constitution,
        amount_usd=amount,
        diagnostics=diagnostics,
        macro_signals=macro_signals,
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
    cape_override: Decimal | None = None,
    macro_provider: MacroSignalsProvider | None = None,
) -> int:
    constitution = load_constitution(config_path)
    snapshot = _resolve_snapshot_for_cli(
        constitution=constitution,
        samples_dir=samples_dir,
        source=source,
    )
    diag_provider = build_default_offline_provider() if offline else None
    core_syms = (
        [
            k
            for k, s in constitution.allocation_strategy.resolved_sleeves().items()
            if s.dca_eligible
        ]
        if constitution.allocation_strategy is not None
        else None
    )
    diagnostics = run_diagnostics(
        symbols=core_syms,
        provider=diag_provider,
        as_of=snapshot.as_of,
    )
    bench_sym = (
        constitution.allocation_strategy.shield_deployment.benchmark_symbol
        if constitution.allocation_strategy is not None
        else "VOO"
    )
    active_macro_provider = macro_provider or (
        build_default_offline_macro_provider() if offline else LiveMacroSignalsProvider()
    )
    macro_signals = active_macro_provider.fetch_macro_signals(
        benchmark_symbol=bench_sym,
        cape_override=cape_override,
        fallback_pe=_extract_benchmark_pe(diagnostics, bench_sym),
        as_of=snapshot.as_of,
    )
    shield_plan = evaluate_shield_deployment(
        snapshot,
        constitution,
        macro_signals,
        diagnostics=diagnostics,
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


def _cmd_serve(
    *,
    host: str,
    port: int,
    config_path: Path,
    samples_dir: Path,
    valuations_path: Path | None,
    journal_path: Path,
) -> int:
    import uvicorn

    from investment_agent.api import ApiSettings, create_app

    settings = ApiSettings(
        config_path=config_path,
        samples_dir=samples_dir,
        valuations_path=valuations_path,
        journal_path=journal_path,
    )
    app = create_app(settings=settings)
    uvicorn.run(app, host=host, port=port)
    return 0


def _cmd_dashboard(
    *,
    host: str,
    port: int,
    api_port: int,
    api_url: str | None,
    config_path: Path,
    samples_dir: Path,
    valuations_path: Path | None,
    journal_path: Path,
) -> int:
    import subprocess
    import time

    import httpx

    from investment_agent.dashboard import app as dashboard_module

    dashboard_file = Path(dashboard_module.__file__).resolve()
    api_proc: subprocess.Popen[bytes] | None = None
    target_api_url = api_url or f"http://127.0.0.1:{api_port}"

    if api_url is None:
        api_cmd = [
            sys.executable,
            "-m",
            "investment_agent",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
            "--config",
            str(config_path),
            "--samples-dir",
            str(samples_dir),
            "--journal",
            str(journal_path),
        ]
        if valuations_path is not None:
            api_cmd.extend(["--valuations", str(valuations_path)])
        api_proc = subprocess.Popen(api_cmd)
        # Wait briefly for local FastAPI server to accept connections
        health_url = f"{target_api_url}/api/v1/health"
        for _ in range(30):
            if api_proc.poll() is not None:
                break
            try:
                resp = httpx.get(health_url, timeout=0.5)
                if resp.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)

    env = os.environ.copy()
    env["INVEST_AGENT_API_URL"] = target_api_url
    streamlit_cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(dashboard_file),
        "--server.address",
        host,
        "--server.port",
        str(port),
        "--server.headless",
        "true",
    ]
    try:
        completed = subprocess.run(streamlit_cmd, env=env, check=False)
        return completed.returncode
    finally:
        if api_proc is not None and api_proc.poll() is None:
            api_proc.terminate()
            try:
                api_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                api_proc.kill()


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
            cape_override=args.cape,
            knowledge_dir=args.knowledge_dir,
            record_ledger=args.record_ledger,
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
    if args.command == "knowledge-status":
        return _cmd_knowledge_status(
            knowledge_dir=args.knowledge_dir,
            config_path=args.config,
            as_of_date=args.as_of,
            output_format=args.output_format,
        )
    if args.command == "review-outcomes":
        return _cmd_review_outcomes(
            knowledge_dir=args.knowledge_dir,
            config_path=args.config,
            as_of_date=args.as_of,
            offline=args.offline,
            output_format=args.output_format,
        )
    if args.command == "detect-patterns":
        return _cmd_detect_patterns(
            knowledge_dir=args.knowledge_dir,
            config_path=args.config,
            as_of_date=args.as_of,
            output_format=args.output_format,
        )
    if args.command == "diagnose":
        return _cmd_diagnose(
            symbols=args.symbols,
            output_format=args.output_format,
            offline=args.offline,
        )
    if args.command == "route-dca":
        return _cmd_route_dca(
            config_path=args.config,
            samples_dir=args.samples_dir,
            source=args.source,
            amount=args.amount,
            offline=args.offline,
            output_format=args.output_format,
            cape_override=args.cape,
        )
    if args.command == "macro-shield":
        return _cmd_macro_shield(
            config_path=args.config,
            samples_dir=args.samples_dir,
            source=args.source,
            offline=args.offline,
            output_format=args.output_format,
            cape_override=args.cape,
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
    if args.command == "serve":
        return _cmd_serve(
            host=args.host,
            port=args.port,
            config_path=args.config,
            samples_dir=args.samples_dir,
            valuations_path=args.valuations,
            journal_path=args.journal,
        )
    if args.command == "dashboard":
        return _cmd_dashboard(
            host=args.host,
            port=args.port,
            api_port=args.api_port,
            api_url=args.api_url,
            config_path=args.config,
            samples_dir=args.samples_dir,
            valuations_path=args.valuations,
            journal_path=args.journal,
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
