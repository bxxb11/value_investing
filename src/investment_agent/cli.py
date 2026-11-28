"""Command-line entry point for Phase 0, Phase 1, and Phase 2 workflows."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from investment_agent.briefing.email_sender import EmailConfig, send_briefing_email
from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.config.constitution import (
    ParameterStatus,
    load_constitution,
    save_constitution,
)
from investment_agent.decisions.challenge import generate_pre_trade_challenge
from investment_agent.decisions.journal import (
    DecisionLog,
    DecisionState,
    JsonlDecisionJournal,
)
from investment_agent.ingestion.deduplicator import deduplicate_transactions
from investment_agent.ingestion.fidelity import (
    parse_fidelity_positions_csv,
    parse_fidelity_transactions_csv,
)
from investment_agent.ingestion.robinhood import (
    parse_robinhood_positions_csv,
    parse_robinhood_transactions_csv,
)
from investment_agent.ingestion.transfers import detect_internal_transfers
from investment_agent.models.domain import (
    Account,
    CashBalance,
    MarketPrice,
    PortfolioSnapshot,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import FundamentalsStatus, ThesisRecord, ValuationAnchor
from investment_agent.portfolio.snapshot import build_portfolio_snapshot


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


def _cmd_reconcile(
    *,
    fidelity_positions: Path | None,
    robinhood_positions: Path | None,
    fidelity_tx: Path | None,
    robinhood_tx: Path | None,
    as_of_date: date | None,
) -> int:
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
        theses[str(sym).upper()] = ThesisRecord(
            symbol=str(sym).upper(),
            status=FundamentalsStatus(node.get("status", "healthy")),
            thesis_summary=node.get("thesis_summary", ""),
            moat_width=node.get("moat_width"),
            earnings_quality_grade=node.get("earnings_quality_grade"),
            capital_allocation_grade=node.get("capital_allocation_grade"),
            kill_criteria=node.get("kill_criteria") or [],
        )
    valuations: dict[str, ValuationAnchor] = {}
    for sym, node in (raw.get("valuations") or {}).items():
        valuations[str(sym).upper()] = ValuationAnchor(
            symbol=str(sym).upper(),
            bear_value=Decimal(str(node["bear_value"])),
            base_value=Decimal(str(node["base_value"])),
            bull_value=Decimal(str(node["bull_value"])),
            assumptions_stale=bool(node.get("assumptions_stale", False)),
            source_ref=str(node.get("source_ref", "")),
        )
    return sectors, theses, valuations


def _cmd_daily_briefing(
    *,
    config_path: Path,
    samples_dir: Path,
    valuations_path: Path | None,
    dry_run: bool,
    as_of_date: date | None,
) -> int:
    constitution = load_constitution(config_path)
    active = set(constitution.confirmed_baseline.active_brokers)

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

    sectors, theses, valuations = _load_pdi_inputs(valuations_path)
    pdi_result = evaluate_portfolio_decisions(
        snapshot,
        constitution,
        theses=theses,
        valuations=valuations,
        sector_by_symbol=sectors,
    )
    briefing = generate_daily_briefing(snapshot, pdi_result, constitution)

    email_sent = send_briefing_email(briefing, EmailConfig.from_env(), dry_run=dry_run)
    print(
        json.dumps(
            {
                "active_brokers": sorted(active),
                "net_liquidation_value": str(snapshot.net_liquidation_value),
                "dq_status": snapshot.dq_report.status.value,
                "is_no_action": briefing.is_no_action,
                "subject": briefing.subject,
                "email_sent": email_sent,
                "recommendations": [
                    {
                        "symbol": r.symbol,
                        "action": r.action.value,
                        "priority": r.resolution_priority.value,
                        "weight_pct": str(r.portfolio_weight_pct),
                        "conflict_note": r.conflict_resolution_note,
                    }
                    for r in pdi_result.recommendations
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
) -> int:
    entry = DecisionLog(
        symbol=symbol.upper(),
        decision_state=state,
        recommended_action=recommended_action,
        executed_price=price,
        executed_quantity=quantity,
        reminder_condition=reminder,
        rejection_reason=reason,
    )
    journal = JsonlDecisionJournal(journal_path)
    journal.append(entry)
    print(entry.model_dump_json(indent=2))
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
    rec_parser.add_argument("--fidelity-positions", type=Path, required=True)
    rec_parser.add_argument("--robinhood-positions", type=Path, required=True)
    rec_parser.add_argument("--fidelity-tx", type=Path, default=None)
    rec_parser.add_argument("--robinhood-tx", type=Path, default=None)
    rec_parser.add_argument("--as-of", type=date.fromisoformat, default=None)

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
        default=Path("data/samples/valuations_sample.yaml"),
    )
    brief_parser.add_argument("--dry-run", action="store_true")
    brief_parser.add_argument("--as-of", type=date.fromisoformat, default=None)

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
    dec_parser.add_argument(
        "--journal",
        type=Path,
        default=Path("data/imports/decision_logs.jsonl"),
    )

    return parser


def main(argv: list[str] | None = None) -> int:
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
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
