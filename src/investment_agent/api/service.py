"""Stateless service layer bridging FastAPI endpoints and deterministic Python engines."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from investment_agent.analytics.metrics import (
    compute_cagr,
    compute_drawdown_pct,
    compute_twr,
    compute_xirr,
    evaluate_ips_constraints,
)
from investment_agent.api.schemas import (
    DataSourceMode,
    DecisionCreateRequest,
    DecisionCreateResponse,
    DecisionListResponse,
    DecisionSourceMode,
    HealthResponse,
    MacroStrategyResponse,
    PDIResponse,
    PortfolioAnalyticsSummary,
    PortfolioOverviewResponse,
    PreTradeChallengeRequest,
    RobinhoodSyncRequest,
    RobinhoodSyncResponse,
    SnapshotHistoryPoint,
)
from investment_agent.config.constitution import InvestmentConstitution, load_constitution
from investment_agent.data_sources.diagnostics_provider import (
    DiagnosticsDataProvider,
    build_default_offline_provider,
)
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
from investment_agent.decisions.challenge import PreTradeChallenge, generate_pre_trade_challenge
from investment_agent.decisions.journal import DecisionLog, JsonlDecisionJournal
from investment_agent.diagnostics import run_diagnostics
from investment_agent.ingestion.deduplicator import deduplicate_transactions
from investment_agent.ingestion.fidelity import (
    parse_fidelity_positions_csv,
    parse_fidelity_transactions_csv,
)
from investment_agent.ingestion.robin_stocks_client import fetch_robin_stocks_bundle
from investment_agent.ingestion.robinhood import (
    parse_robinhood_positions_csv,
    parse_robinhood_transactions_csv,
)
from investment_agent.ingestion.robinhood_live import normalize_robinhood_payload
from investment_agent.ingestion.transfers import detect_internal_transfers
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    CashBalance,
    DataQualityStatus,
    MarketPrice,
    PortfolioSnapshot,
    Position,
    Transaction,
    TransactionType,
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
    route_monthly_dca,
)


@dataclass(slots=True)
class ApiSettings:
    """Configuration for the stateless REST API service."""

    config_path: Path = field(default_factory=lambda: Path("config/investment_constitution.yaml"))
    samples_dir: Path = field(default_factory=lambda: Path("data/samples"))
    valuations_path: Path | None = None
    journal_path: Path = field(default_factory=lambda: Path("data/imports/decision_logs.jsonl"))
    auth_token: str | None = field(default_factory=lambda: os.environ.get("API_AUTH_TOKEN") or None)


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


def _load_pdi_inputs(
    valuations_path: Path | None,
) -> tuple[dict[str, str], dict[str, ThesisRecord], dict[str, ValuationAnchor]]:
    if valuations_path is None or not valuations_path.exists():
        return {}, {}, {}
    raw = yaml.safe_load(valuations_path.read_text(encoding="utf-8")) or {}
    sectors = {str(k).upper(): str(v) for k, v in (raw.get("sectors") or {}).items()}
    theses: dict[str, ThesisRecord] = {}
    for sym, data in (raw.get("theses") or {}).items():
        s = str(sym).upper()
        theses[s] = ThesisRecord(
            symbol=s,
            status=FundamentalsStatus(data.get("status", "healthy")),
            thesis_summary=str(data.get("thesis_summary", "")),
            moat_width=data.get("moat_width"),
            earnings_quality_grade=data.get("earnings_quality_grade"),
            capital_allocation_grade=data.get("capital_allocation_grade"),
            kill_criteria=list(data.get("kill_criteria") or []),
            as_of=date.fromisoformat(str(data["as_of"])) if data.get("as_of") else None,
            last_reviewed=(
                date.fromisoformat(str(data["last_reviewed"]))
                if data.get("last_reviewed")
                else None
            ),
        )
    valuations: dict[str, ValuationAnchor] = {}
    for sym, data in (raw.get("valuations") or {}).items():
        s = str(sym).upper()
        valuations[s] = ValuationAnchor(
            symbol=s,
            bear_value=Decimal(str(data["bear_value"])),
            base_value=Decimal(str(data["base_value"])),
            bull_value=Decimal(str(data["bull_value"])),
            assumptions_stale=bool(data.get("assumptions_stale", False)),
            as_of=date.fromisoformat(str(data["as_of"])) if data.get("as_of") else None,
            source_ref=str(data.get("source_ref", "")),
        )
    return sectors, theses, valuations


class InvestmentApiService:
    """Stateless orchestrator for all Phase 2 REST API endpoints."""

    def __init__(
        self,
        settings: ApiSettings | None = None,
        *,
        repo: SupabasePortfolioRepository | None = None,
        market_provider: MarketDataProvider | None = None,
        macro_provider: MacroSignalsProvider | None = None,
        diagnostics_provider: DiagnosticsDataProvider | None = None,
        edgar_client: SecEdgarClient | None = None,
        robinhood_fetcher: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.settings = settings or ApiSettings()
        self._injected_repo = repo
        self._market_provider = market_provider
        self._macro_provider = macro_provider
        self._diagnostics_provider = diagnostics_provider
        self._edgar_client = edgar_client
        self._robinhood_fetcher = robinhood_fetcher

    def _get_repo(self) -> SupabasePortfolioRepository | None:
        if self._injected_repo is not None:
            return self._injected_repo
        cfg = SupabaseConfig.from_env()
        if cfg.url and cfg.service_role_key:
            return SupabasePortfolioRepository(cfg)
        return None

    def _load_constitution(self) -> InvestmentConstitution:
        return load_constitution(self.settings.config_path)

    def _build_csv_snapshot(
        self,
        constitution: InvestmentConstitution,
    ) -> tuple[PortfolioSnapshot, list[Transaction]]:
        active = set(constitution.confirmed_baseline.active_brokers)
        samples = self.settings.samples_dir
        fid_pos = samples / "fidelity_positions_sample.csv" if "fidelity" in active else None
        fid_tx = samples / "fidelity_transactions_sample.csv" if "fidelity" in active else None
        if "robinhood" in active:
            rh_110k = samples / "robinhood_110k_sample.csv"
            rh_pos = rh_110k if rh_110k.exists() else samples / "robinhood_positions_sample.csv"
            rh_tx = samples / "robinhood_transactions_sample.csv"
        else:
            rh_pos = None
            rh_tx = None

        ref_date = date(2026, 11, 27)
        snapshot_ts = datetime(ref_date.year, ref_date.month, ref_date.day, 16, 0, tzinfo=UTC)

        accounts: list[Account] = []
        positions: list[Position] = []
        cash_balances: list[CashBalance] = []

        if fid_pos is not None and fid_pos.is_file():
            f_accts, f_pos, f_cash = parse_fidelity_positions_csv(fid_pos, as_of=snapshot_ts)
            accounts.extend(f_accts)
            positions.extend(f_pos)
            cash_balances.extend(f_cash)

        if rh_pos is not None and rh_pos.is_file():
            r_accts, r_pos, r_cash = parse_robinhood_positions_csv(rh_pos, as_of=snapshot_ts)
            accounts.extend(r_accts)
            positions.extend(r_pos)
            cash_balances.extend(r_cash)

        raw_txs: list[Transaction] = []
        if fid_tx is not None and fid_tx.is_file():
            raw_txs.extend(parse_fidelity_transactions_csv(fid_tx))
        if rh_tx is not None and rh_tx.is_file():
            raw_txs.extend(parse_robinhood_transactions_csv(rh_tx))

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
        return snapshot, transfers.transactions

    def _resolve_snapshot(
        self,
        *,
        constitution: InvestmentConstitution,
        source: DataSourceMode,
        offline: bool,
    ) -> tuple[PortfolioSnapshot, str, list[Transaction], list[SnapshotHistoryPoint]]:
        active = sorted(constitution.confirmed_baseline.active_brokers)
        repo = self._get_repo()

        snapshot: PortfolioSnapshot | None = None
        data_source = "csv"
        transactions: list[Transaction] = []
        history: list[SnapshotHistoryPoint] = []

        if source in {"auto", "supabase"}:
            if repo is not None:
                persisted = repo.latest_snapshot(passed_only=False, active_brokers=active)
                if persisted is not None:
                    _, snapshot = persisted
                    data_source = "supabase"
                    transactions = repo.list_transactions(limit=500)
                    raw_hist = repo.list_snapshot_history(limit=90, passed_only=False)
                    history = [
                        SnapshotHistoryPoint(
                            as_of=datetime.fromisoformat(str(r["as_of"]).replace("Z", "+00:00")),
                            net_liquidation_value=Decimal(str(r["net_liquidation_value"])),
                            invested_value=Decimal(str(r["invested_value"])),
                            total_cash=Decimal(str(r["total_cash"])),
                            net_external_contributions=Decimal(
                                str(r.get("net_external_contributions") or "0")
                            ),
                            dq_status=DataQualityStatus(r.get("dq_status") or "passed"),
                        )
                        for r in raw_hist
                    ]
                elif source == "supabase":
                    raise ValueError(
                        "No persisted snapshot found in Supabase for active brokers."
                    )
            elif source == "supabase":
                raise ValueError(
                    "source='supabase' requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY "
                    "are not configured."
                )

        if snapshot is None:
            snapshot, transactions = self._build_csv_snapshot(constitution)
            data_source = "csv"
            history = [
                SnapshotHistoryPoint(
                    as_of=snapshot.as_of,
                    net_liquidation_value=snapshot.net_liquidation_value,
                    invested_value=snapshot.invested_value,
                    total_cash=snapshot.total_cash,
                    net_external_contributions=snapshot.net_external_contributions,
                    dq_status=snapshot.dq_report.status,
                )
            ]

        if data_source == "supabase" and not offline and snapshot.positions:
            provider = self._market_provider or YFinanceMarketDataProvider()
            symbols = sorted({pos.symbol for pos in snapshot.positions})
            fetched_prices = provider.fetch_latest_prices(symbols)
            if fetched_prices:
                snapshot = refresh_snapshot_with_market_prices(
                    snapshot,
                    fetched_prices,
                    reference_date=date.today(),
                    as_of=datetime.now(UTC),
                )

        return snapshot, data_source, transactions, history

    def _resolve_valuations_path(self, data_source: str) -> Path | None:
        if self.settings.valuations_path is not None:
            return self.settings.valuations_path
        candidate = self.settings.samples_dir / "valuations_sample.yaml"
        if data_source == "csv" and candidate.is_file():
            return candidate
        return candidate if candidate.is_file() else None

    def _compute_analytics(
        self,
        snapshot: PortfolioSnapshot,
        transactions: list[Transaction],
        history: list[SnapshotHistoryPoint],
    ) -> PortfolioAnalyticsSummary:
        nlv = snapshot.net_liquidation_value
        peak_nlv = max(
            [nlv, *(pt.net_liquidation_value for pt in history)],
            default=nlv,
        )
        drawdown_pct = compute_drawdown_pct(peak_nlv, nlv)

        # Compute XIRR from external cashflows + ending NLV
        cashflows: list[tuple[date, Decimal]] = []
        for tx in transactions:
            if tx.is_internal_transfer:
                continue
            if tx.tx_type == TransactionType.DEPOSIT:
                cashflows.append((tx.tx_date, -abs(tx.net_amount)))
            elif tx.tx_type == TransactionType.WITHDRAWAL:
                cashflows.append((tx.tx_date, abs(tx.net_amount)))
            elif tx.tx_type == TransactionType.BUY:
                cashflows.append((tx.tx_date, -abs(tx.net_amount)))
            elif tx.tx_type in {TransactionType.SELL, TransactionType.DIVIDEND}:
                cashflows.append((tx.tx_date, abs(tx.net_amount)))
        if cashflows and nlv > Decimal("0"):
            cashflows.append((snapshot.as_of.date(), nlv))
        xirr = compute_xirr(cashflows)
        xirr_pct = (xirr * Decimal("100")).quantize(Decimal("0.01")) if xirr is not None else None

        # Compute TWR and CAGR from historical snapshots when >= 2 points exist
        twr_pct: Decimal | None = None
        cagr_pct: Decimal | None = None
        if len(history) >= 2:
            subreturns: list[Decimal] = []
            for prev, curr in zip(history, history[1:], strict=False):
                if prev.net_liquidation_value > Decimal("0"):
                    delta_contrib = (
                        curr.net_external_contributions - prev.net_external_contributions
                    )
                    ret = (
                        curr.net_liquidation_value - prev.net_liquidation_value - delta_contrib
                    ) / prev.net_liquidation_value
                    subreturns.append(ret)
            if subreturns:
                twr = compute_twr(subreturns)
                twr_pct = (twr * Decimal("100")).quantize(Decimal("0.01"))

            first = history[0]
            last = history[-1]
            days = (last.as_of - first.as_of).days
            if days > 0:
                years = Decimal(str(days)) / Decimal("365")
                cagr = compute_cagr(
                    first.net_liquidation_value,
                    last.net_liquidation_value,
                    years,
                )
                if cagr is not None:
                    cagr_pct = (cagr * Decimal("100")).quantize(Decimal("0.01"))

        return PortfolioAnalyticsSummary(
            xirr_pct=xirr_pct,
            twr_pct=twr_pct,
            cagr_pct=cagr_pct,
            drawdown_pct=drawdown_pct,
            peak_nlv=peak_nlv,
        )

    def get_health(self) -> HealthResponse:
        constitution = self._load_constitution()
        return HealthResponse(
            status="ok",
            execution_mode=constitution.execution_mode,
            constitution_version=constitution.version,
            supabase_configured=self._get_repo() is not None,
            active_brokers=list(constitution.confirmed_baseline.active_brokers),
        )

    def get_portfolio_overview(
        self,
        *,
        source: DataSourceMode = "auto",
        offline: bool = False,
    ) -> PortfolioOverviewResponse:
        constitution = self._load_constitution()
        snapshot, data_source, transactions, history = self._resolve_snapshot(
            constitution=constitution,
            source=source,
            offline=offline,
        )
        sectors, _, _ = _load_pdi_inputs(self._resolve_valuations_path(data_source))
        analytics = self._compute_analytics(snapshot, transactions, history)
        ips_check = evaluate_ips_constraints(
            snapshot,
            constitution,
            sector_by_symbol=sectors,
            peak_nlv=analytics.peak_nlv if analytics.peak_nlv > Decimal("0") else None,
        )
        rebalance = (
            check_rebalance_5_25(snapshot, constitution)
            if constitution.allocation_strategy is not None
            else None
        )
        return PortfolioOverviewResponse(
            data_source=data_source,
            active_brokers=list(constitution.confirmed_baseline.active_brokers),
            snapshot=snapshot,
            ips_check=ips_check,
            rebalance=rebalance,
            analytics=analytics,
            history=history,
        )

    def get_macro_and_dca(
        self,
        *,
        source: DataSourceMode = "auto",
        offline: bool = False,
        amount_usd: Decimal | None = None,
        cape_override: Decimal | None = None,
    ) -> MacroStrategyResponse:
        constitution = self._load_constitution()
        if constitution.allocation_strategy is None:
            raise ValueError("allocation_strategy is not configured in constitution YAML.")

        snapshot, data_source, _, _ = self._resolve_snapshot(
            constitution=constitution,
            source=source,
            offline=offline,
        )
        core_syms = [
            k
            for k, s in constitution.allocation_strategy.resolved_sleeves().items()
            if s.dca_eligible
        ]
        diag_provider = self._diagnostics_provider or (
            build_default_offline_provider() if offline else None
        )
        diagnostics = run_diagnostics(
            symbols=core_syms,
            provider=diag_provider,
            as_of=snapshot.as_of,
        )
        bench_sym = constitution.allocation_strategy.shield_deployment.benchmark_symbol
        macro_provider = self._macro_provider or (
            build_default_offline_macro_provider() if offline else LiveMacroSignalsProvider()
        )
        macro_signals = macro_provider.fetch_macro_signals(
            benchmark_symbol=bench_sym,
            cape_override=cape_override,
            fallback_pe=_extract_benchmark_pe(diagnostics, bench_sym),
            as_of=snapshot.as_of,
        )
        dca_plan = route_monthly_dca(
            snapshot,
            constitution,
            amount_usd=amount_usd,
            diagnostics=diagnostics,
            macro_signals=macro_signals,
        )
        rebalance = check_rebalance_5_25(snapshot, constitution)
        shield_plan = dca_plan.shield_plan or evaluate_shield_deployment(
            snapshot,
            constitution,
            macro_signals,
            diagnostics=diagnostics,
        )
        return MacroStrategyResponse(
            data_source=data_source,
            as_of=snapshot.as_of,
            dca_plan=dca_plan,
            rebalance=rebalance,
            shield_plan=shield_plan,
        )

    def get_pdi_recommendations(
        self,
        *,
        source: DataSourceMode = "auto",
        offline: bool = False,
    ) -> PDIResponse:
        constitution = self._load_constitution()
        snapshot, data_source, _, _ = self._resolve_snapshot(
            constitution=constitution,
            source=source,
            offline=offline,
        )
        sectors, theses, valuations = _load_pdi_inputs(self._resolve_valuations_path(data_source))
        portfolio_syms = [agg.symbol for agg in snapshot.aggregated_positions]
        diag_provider = self._diagnostics_provider or (
            build_default_offline_provider() if offline else None
        )
        diagnostics = run_diagnostics(
            portfolio_symbols=portfolio_syms,
            provider=diag_provider,
            as_of=snapshot.as_of,
            calibration=constitution.engine_calibration,
        )
        active_edgar = (
            self._edgar_client
            if self._edgar_client is not None
            else (SecEdgarClient() if not offline else None)
        )
        fundamentals_by_symbol: dict[str, FundamentalSummary] = {}
        if active_edgar is not None:
            ref_day = snapshot.as_of.date()
            for agg in snapshot.aggregated_positions:
                if agg.asset_type != AssetType.EQUITY:
                    continue
                sym = agg.symbol.upper()
                try:
                    fundamentals_by_symbol[sym] = active_edgar.fetch_fundamental_summary(
                        sym, reference_date=ref_day
                    )
                except Exception:
                    continue
        pdi_result = evaluate_portfolio_decisions(
            snapshot,
            constitution,
            theses=theses,
            valuations=valuations,
            sector_by_symbol=sectors,
            diagnostics=diagnostics,
            fundamentals_by_symbol=fundamentals_by_symbol or None,
        )
        return PDIResponse(
            data_source=data_source,
            as_of=snapshot.as_of,
            dq_status=snapshot.dq_report.status,
            pdi_result=pdi_result,
        )

    def build_pre_trade_challenge(
        self,
        request: PreTradeChallengeRequest,
    ) -> PreTradeChallenge:
        constitution = self._load_constitution()
        snapshot, data_source, _, _ = self._resolve_snapshot(
            constitution=constitution,
            source=request.source,
            offline=request.offline,
        )
        _, theses, valuations = _load_pdi_inputs(self._resolve_valuations_path(data_source))
        sym = request.symbol.strip().upper()
        return generate_pre_trade_challenge(
            symbol=sym,
            proposed_action=request.proposed_action.strip(),
            snapshot=snapshot,
            constitution=constitution,
            valuation=valuations.get(sym),
            thesis=theses.get(sym),
        )

    def list_decisions(
        self,
        *,
        source: DecisionSourceMode = "auto",
        limit: int = 100,
    ) -> DecisionListResponse:
        repo = self._get_repo()
        if source in {"auto", "supabase"} and repo is not None:
            entries = repo.list_decision_logs(limit=limit)
            return DecisionListResponse(source="supabase", entries=entries)
        if source == "supabase":
            raise ValueError(
                "source='supabase' requested, but Supabase credentials are not configured."
            )
        journal = JsonlDecisionJournal(self.settings.journal_path)
        entries = list(reversed(journal.list_all()))[:limit]
        return DecisionListResponse(source="local", entries=entries)

    def create_decision(self, request: DecisionCreateRequest) -> DecisionCreateResponse:
        entry = DecisionLog(
            symbol=request.symbol.strip().upper(),
            decision_state=request.decision_state,
            recommended_action=request.recommended_action.strip(),
            executed_price=request.executed_price,
            executed_quantity=request.executed_quantity,
            reminder_condition=request.reminder_condition,
            rejection_reason=request.rejection_reason,
            pre_trade_challenge_notes=request.pre_trade_challenge_notes.strip(),
        )
        persisted_to: list[str] = []

        journal = JsonlDecisionJournal(self.settings.journal_path)
        journal.append(entry)
        persisted_to.append("local_jsonl")

        repo = self._get_repo()
        if repo is not None:
            repo.save_decision_log(entry)
            persisted_to.append("supabase")

        return DecisionCreateResponse(entry=entry, persisted_to=persisted_to)

    def sync_robinhood(self, request: RobinhoodSyncRequest) -> RobinhoodSyncResponse:
        constitution = self._load_constitution()
        param = constitution.parameters.get("account_tax_types")
        account_types: dict[str, AccountType] = {}
        if param is not None and isinstance(param.value, dict):
            for key, val in param.value.items():
                try:
                    account_types[str(key)] = AccountType(str(val))
                except ValueError:
                    account_types[str(key)] = AccountType.UNKNOWN

        fetcher = self._robinhood_fetcher or fetch_robin_stocks_bundle
        raw_payload = fetcher()
        sync_source = "robin_stocks:readonly"
        snapshot_ts = datetime.now(UTC)
        ref_date = snapshot_ts.date()

        accounts, positions, cash_balances, raw_txs = normalize_robinhood_payload(
            raw_payload,
            as_of=snapshot_ts,
            source=sync_source,
            account_types=account_types,
        )
        dedup = deduplicate_transactions(raw_txs)
        transfers = detect_internal_transfers(dedup.unique_transactions)

        market_prices: list[MarketPrice] = []
        if request.live_prices and positions:
            provider = self._market_provider or YFinanceMarketDataProvider()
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

        repo = self._get_repo() if request.save_supabase is not False else None
        should_save = (request.save_supabase is True) or (
            request.save_supabase is None and repo is not None
        )
        if request.save_supabase is True and repo is None:
            raise ValueError(
                "save_supabase=true requested, but SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY "
                "are not configured."
            )

        snapshot_id: int | None = None
        inserted_txs = 0
        if should_save and repo is not None:
            repo.upsert_accounts(accounts)
            inserted_txs = repo.append_transactions(transfers.transactions)
            snapshot_id = repo.save_snapshot(snapshot)
            if market_prices:
                repo.save_market_prices(market_prices)

        return RobinhoodSyncResponse(
            source=sync_source,
            as_of=snapshot.as_of,
            accounts=[a.account_id for a in snapshot.accounts],
            net_liquidation_value=snapshot.net_liquidation_value,
            invested_value=snapshot.invested_value,
            total_cash=snapshot.total_cash,
            positions_count=len(snapshot.aggregated_positions),
            transactions_parsed=len(transfers.transactions),
            transactions_inserted=inserted_txs,
            dq_status=snapshot.dq_report.status,
            saved_to_supabase=bool(should_save and repo is not None),
            snapshot_id=snapshot_id,
        )

