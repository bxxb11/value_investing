"""Deterministic Robinhood FIFO cost-basis, wash-sale, and tax-saving engine."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.models.domain import (
    AccountType,
    Broker,
    PortfolioSnapshot,
    Transaction,
    TransactionType,
)
from investment_agent.tax.models import (
    ApproachingLongTermLot,
    CostBasisStatus,
    FifoPositionDrift,
    HarvestCandidate,
    HoldingTerm,
    OptionRealizedRecord,
    PairedTaxPlan,
    RealizedSaleRecord,
    RobinhoodTaxReport,
    SymbolYtdTaxSummary,
    TaxActionPriority,
    TaxSavingAction,
)

_Q2 = Decimal("0.01")
_ZERO = Decimal("0")
_EPS = Decimal("0.0001")
_IRA_TYPES = {AccountType.ROTH_IRA, AccountType.TRADITIONAL_IRA, AccountType.ROLLOVER_IRA}
_OPTION_PREFIXES = ("BTO", "STO", "BTC", "STC")
_CONTRACT_RE = re.compile(
    r"^(?P<underlying>[A-Z0-9.\-]+)\s+(?P<exp>\d{4}-\d{2}-\d{2})\s+(?P<strike>\d+(?:\.\d+)?)(?P<cp>[CP])$"
)


@dataclass
class _OpenLot:
    lot_id: str
    acquired_date: date
    original_qty: Decimal
    remaining_qty: Decimal
    cost_per_share: Decimal


@dataclass
class _OpenOptionLot:
    open_date: date
    remaining_qty: Decimal
    premium_per_contract: Decimal


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_Q2, rounding=ROUND_HALF_UP)


def _add_one_year(d: date) -> date:
    """Return the 1-year anniversary date (Feb 29 maps to Feb 28 in non-leap years)."""
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return date(d.year + 1, 2, 28)


def _last_us_trading_day(year: int) -> date:
    """Return Dec 31 stepped back over Saturday/Sunday (simple weekend-aware estimate)."""
    d = date(year, 12, 31)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _infer_account_type(account_id: str, account_name: str = "") -> AccountType:
    combined = f"{account_id} {account_name}".lower()
    if "roth" in combined:
        return AccountType.ROTH_IRA
    if "rollover" in combined:
        return AccountType.ROLLOVER_IRA
    if "traditional" in combined or "ira" in combined:
        return AccountType.TRADITIONAL_IRA
    return AccountType.TAXABLE


def _extract_option_code(tx: Transaction) -> str | None:
    """Return BTO/STO/BTC/STC if transaction is an option trade, else None."""
    desc = (tx.description or "").strip()
    if desc.upper().startswith("OPT:"):
        code = desc[4:].split(None, 1)[0].upper().rstrip(":,-")
        if code in _OPTION_PREFIXES:
            return code
    first_token = desc.split(None, 1)[0].upper().rstrip(":,-") if desc else ""
    if first_token in _OPTION_PREFIXES:
        return first_token
    if "option" in desc.lower():
        return "OPT"
    return None


def _is_option_tx(tx: Transaction) -> bool:
    return _extract_option_code(tx) is not None


def _parse_option_contract(
    contract: str,
) -> tuple[str, date | None, Decimal | None, str]:
    cleaned = contract.strip().upper()
    match = _CONTRACT_RE.match(cleaned)
    if match:
        exp_dt: date | None = None
        try:
            exp_dt = date.fromisoformat(match.group("exp"))
        except ValueError:
            exp_dt = None
        return (
            match.group("underlying"),
            exp_dt,
            Decimal(match.group("strike")),
            "call" if match.group("cp") == "C" else "put",
        )
    parts = cleaned.split()
    underlying = parts[0] if parts else cleaned
    return underlying, None, None, ""


def _calc_position_pnl(
    *,
    market_value: Decimal,
    quantity: Decimal | None,
    average_cost: Decimal | None,
    explicit_pnl: Decimal | None = None,
) -> tuple[Decimal | None, Decimal | None]:
    cost_basis: Decimal | None = None
    if (
        quantity is not None
        and average_cost is not None
        and quantity > _ZERO
        and average_cost > _ZERO
    ):
        cost_basis = _q2(quantity * average_cost)
    pnl_usd: Decimal | None = None
    if explicit_pnl is not None:
        pnl_usd = _q2(explicit_pnl)
    elif cost_basis is not None:
        pnl_usd = _q2(market_value - cost_basis)
    if pnl_usd is None:
        return None, None
    pnl_pct: Decimal | None = None
    if cost_basis is not None and cost_basis > _ZERO:
        pnl_pct = ((pnl_usd / cost_basis) * Decimal("100")).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP
        )
    return pnl_usd, pnl_pct


def _deduplicate_robinhood_txs(transactions: list[Transaction]) -> list[Transaction]:
    """Keep Robinhood rows deduplicated by broker_tx_id (preferring resolved symbol), then fp."""
    by_broker_id: dict[tuple[str, str], Transaction] = {}
    without_broker_id: dict[str, Transaction] = {}

    for tx in transactions:
        if tx.broker != Broker.ROBINHOOD:
            continue
        bid = (tx.broker_tx_id or "").strip()
        if bid:
            key = (tx.account_id, bid)
            existing = by_broker_id.get(key)
            if existing is None or (
                not (existing.symbol or "").strip() and (tx.symbol or "").strip()
            ):
                by_broker_id[key] = tx
        else:
            existing_fp = without_broker_id.get(tx.fingerprint)
            if existing_fp is None or (
                not (existing_fp.symbol or "").strip() and (tx.symbol or "").strip()
            ):
                without_broker_id[tx.fingerprint] = tx

    seen_fps: set[str] = set()
    result: list[Transaction] = []
    for tx in [*by_broker_id.values(), *without_broker_id.values()]:
        if tx.fingerprint not in seen_fps:
            seen_fps.add(tx.fingerprint)
            result.append(tx)
    return result


def _estimate_holding_term_from_lots(lots: list[_OpenLot], ref_date: date) -> HoldingTerm:
    active = [lot for lot in lots if lot.remaining_qty > _EPS]
    if not active:
        return HoldingTerm.UNKNOWN
    has_st = False
    has_lt = False
    for lot in active:
        if ref_date > _add_one_year(lot.acquired_date):
            has_lt = True
        else:
            has_st = True
    if has_st and has_lt:
        return HoldingTerm.MIXED
    return HoldingTerm.LONG_TERM if has_lt else HoldingTerm.SHORT_TERM


def _suggested_replacement(symbol: str, *, is_prohibited: bool, is_core_etf: bool) -> str:
    if is_prohibited:
        return "卖出后勿回补；优先转入欠配核心 ETF（VOO/QQQM/SCHD/VXUS）或 SGOV。"
    if is_core_etf:
        sym = symbol.upper()
        if sym in {"VOO", "SPY", "IVV"}:
            return "若需保留美股大盘敞口，可避开实质相同标的（例如等待31天或用 VTI/ITOT 替代）。"
        if sym in {"QQQM", "QQQ"}:
            return "避免在30天内互换 QQQ/QQQM（实质相同），可等待31天或暂放 VUG/SGOV。"
        if sym in {"SCHD", "CGDV"}:
            return "可等待31天后回补，或暂转至非实质相同价值/红利 ETF（如 VTV/VYM）。"
        if sym == "VXUS":
            return "可等待31天后回补，或暂转至 IXUS/VEA（注意避免跟踪同一指数）。"
        return "可等待31天后回补，或暂放 SGOV 现金护盾。"
    return "若看好长期逻辑可于31天后回补，或将资金并入欠配核心 ETF。"


def analyze_robinhood_taxes(
    snapshot: PortfolioSnapshot,
    transactions: list[Transaction],
    constitution: InvestmentConstitution,
    *,
    tax_year: int | None = None,
    as_of_date: date | None = None,
    short_term_tax_rate_pct: Decimal | None = None,
    long_term_tax_rate_pct: Decimal | None = None,
    prior_year_loss_carryforward_usd: Decimal | None = None,
) -> RobinhoodTaxReport:
    """Compute YTD Robinhood realized sales, Schedule D estimate, and tax-saving action plan."""
    tax_cfg = constitution.tax_profile
    effective_as_of = as_of_date or snapshot.as_of.date()
    target_year = tax_year if tax_year is not None else effective_as_of.year
    year_end = date(target_year, 12, 31)
    cutoff_date = min(effective_as_of, year_end)
    wash_window_end = min(date(target_year + 1, 1, 30), effective_as_of)

    st_rate_pct = (
        short_term_tax_rate_pct
        if short_term_tax_rate_pct is not None
        else tax_cfg.short_term_tax_rate_pct
    )
    lt_rate_pct = (
        long_term_tax_rate_pct
        if long_term_tax_rate_pct is not None
        else tax_cfg.long_term_tax_rate_pct
    )
    carryforward_usd = (
        prior_year_loss_carryforward_usd
        if prior_year_loss_carryforward_usd is not None
        else tax_cfg.prior_year_loss_carryforward_usd
    )
    annual_deduction = tax_cfg.annual_ordinary_loss_deduction_usd
    min_harvest_loss = tax_cfg.min_harvest_loss_usd

    st_rate = st_rate_pct / Decimal("100")
    lt_rate = lt_rate_pct / Decimal("100")

    days_left = (
        max(0, (year_end - effective_as_of).days)
        if effective_as_of.year <= target_year
        else 0
    )
    last_trading_day = _last_us_trading_day(target_year)

    # Prohibited & Core ETF sets from constitution
    prohibited_syms: set[str] = set()
    core_etfs: set[str] = set()
    if constitution.allocation_strategy is not None:
        prohibited_syms = constitution.allocation_strategy.prohibited_set()
        for key, sleeve in constitution.allocation_strategy.resolved_sleeves().items():
            if sleeve.role == "core_etf":
                core_etfs.add(key.upper())
                core_etfs.update(p.upper() for p in sleeve.proxy_symbols)

    # Account metadata
    acct_type_map: dict[str, AccountType] = {}
    acct_name_map: dict[str, str] = {}
    for acct in snapshot.accounts:
        if acct.broker == Broker.ROBINHOOD:
            acct_type_map[acct.account_id] = acct.account_type
            acct_name_map[acct.account_id] = acct.account_name or acct.account_id

    rh_txs = _deduplicate_robinhood_txs(transactions)
    for tx in rh_txs:
        if tx.account_id not in acct_type_map:
            acct_type_map[tx.account_id] = _infer_account_type(tx.account_id)
            acct_name_map[tx.account_id] = tx.account_id

    # Snapshot accounts with positions
    taxable_acct_ids_from_snap: set[str] = set()
    fidelity_symbols: set[str] = set()
    rh_held_accounts_by_symbol: dict[str, set[str]] = defaultdict(set)
    snapshot_qty_by_acct_sym: dict[tuple[str, str], Decimal] = {}
    for pos in snapshot.positions:
        sym = pos.symbol.upper()
        if pos.broker == Broker.FIDELITY:
            fidelity_symbols.add(sym)
        elif pos.broker == Broker.ROBINHOOD:
            atype = acct_type_map.get(pos.account_id, pos.account_type)
            if atype == AccountType.UNKNOWN:
                atype = _infer_account_type(pos.account_id)
            acct_type_map[pos.account_id] = atype
            acct_name_map.setdefault(pos.account_id, pos.account_id)
            rh_held_accounts_by_symbol[sym].add(pos.account_id)
            if pos.quantity is not None and pos.quantity > _ZERO:
                snapshot_qty_by_acct_sym[(pos.account_id, sym)] = (
                    snapshot_qty_by_acct_sym.get((pos.account_id, sym), _ZERO) + pos.quantity
                )
            if atype == AccountType.TAXABLE:
                taxable_acct_ids_from_snap.add(pos.account_id)

    for aid, atype in acct_type_map.items():
        if (
            atype == AccountType.TAXABLE
            and aid not in taxable_acct_ids_from_snap
            and any(a.account_id == aid for a in snapshot.accounts)
        ):
            taxable_acct_ids_from_snap.add(aid)

    tx_account_ids = {tx.account_id for tx in rh_txs}
    taxable_acct_ids = sorted(taxable_acct_ids_from_snap)
    taxable_acct_names = [acct_name_map.get(aid, aid) for aid in taxable_acct_ids]
    taxable_with_tx = sorted(aid for aid in taxable_acct_ids if aid in tx_account_ids)
    taxable_missing_tx = sorted(
        aid
        for aid in taxable_acct_ids
        if aid not in tx_account_ids
        and any(
            p.broker == Broker.ROBINHOOD and p.account_id == aid for p in snapshot.positions
        )
    )

    data_warnings: list[str] = []
    if taxable_missing_tx:
        missing_labels = ", ".join(acct_name_map.get(aid, aid) for aid in taxable_missing_tx)
        data_warnings.append(
            f"以下应税账户尚无交易流水同步：{missing_labels}。请重新运行 sync-robinhood 补齐。"
        )

    # Separate stock/ETF transactions from option transactions
    equity_txs: list[Transaction] = []
    option_txs: list[Transaction] = []
    unstructured_option_count = 0
    for tx in rh_txs:
        if tx.tx_date > wash_window_end:
            continue
        opt_code = _extract_option_code(tx)
        if opt_code is not None and tx.tx_type in {TransactionType.BUY, TransactionType.SELL}:
            if opt_code in _OPTION_PREFIXES and tx.tx_date <= cutoff_date:
                option_txs.append(tx)
            elif tx.tx_date.year == target_year:
                unstructured_option_count += 1
            continue
        equity_txs.append(tx)

    if unstructured_option_count > 0:
        data_warnings.append(
            f"发现 {unstructured_option_count} 笔未标注开平仓方向的历史期权交易，"
            "请重新运行 sync-robinhood 补齐期权合约明细。"
        )

    # Index all Robinhood BUY transactions across both taxable & IRA accounts for wash-sale checks
    rh_buys_by_symbol: dict[str, list[Transaction]] = defaultdict(list)
    for tx in equity_txs:
        if tx.tx_type == TransactionType.BUY and tx.symbol and tx.symbol.strip():
            rh_buys_by_symbol[tx.symbol.strip().upper()].append(tx)

    # Chronological FIFO execution (process <= cutoff_date; same-day BUY/SPLIT before SELL)
    fifo_txs = [tx for tx in equity_txs if tx.tx_date <= cutoff_date]
    fifo_txs.sort(
        key=lambda t: (
            t.tx_date,
            0 if t.tx_type in {TransactionType.BUY, TransactionType.SPLIT} else 1,
            t.broker_tx_id or t.fingerprint,
        )
    )

    lots_by_key: dict[tuple[str, str], list[_OpenLot]] = defaultdict(list)
    realized_sales: list[RealizedSaleRecord] = []
    roth_ira_sell_count = 0
    roth_ira_sell_proceeds = _ZERO
    ytd_taxable_dividends = _ZERO
    missing_symbol_buy_count = 0
    split_seen = False

    # Store remaining lots snapshot right after each taxable loss sell for accurate §1091 check
    pending_wash_checks: list[tuple[int, date, str, str, set[str]]] = []

    for tx in fifo_txs:
        acct_type = acct_type_map.get(tx.account_id, _infer_account_type(tx.account_id))
        is_taxable = acct_type == AccountType.TAXABLE
        sym = tx.symbol.strip().upper() if tx.symbol and tx.symbol.strip() else None

        if tx.tx_type == TransactionType.DIVIDEND:
            if tx.tx_date.year == target_year and is_taxable and tx.net_amount > _ZERO:
                ytd_taxable_dividends += tx.net_amount
            continue

        if tx.tx_type == TransactionType.SPLIT:
            if sym and tx.quantity is not None and tx.quantity > _ZERO:
                key = (tx.account_id, sym)
                open_lots = lots_by_key.get(key, [])
                existing_qty = sum((lot.remaining_qty for lot in open_lots), _ZERO)
                if existing_qty > _ZERO:
                    ratio = (existing_qty + tx.quantity) / existing_qty
                    for lot in open_lots:
                        lot.remaining_qty *= ratio
                        lot.original_qty *= ratio
                        lot.cost_per_share /= ratio
                    split_seen = True
            continue

        if tx.tx_type == TransactionType.BUY:
            if not sym:
                if tx.tx_date.year == target_year:
                    missing_symbol_buy_count += 1
                continue
            qty = tx.quantity
            if qty is None or qty <= _ZERO:
                continue
            total_cost = abs(tx.net_amount) + tx.fees if tx.net_amount != _ZERO else (
                (tx.price or _ZERO) * qty + tx.fees
            )
            cost_per_share = total_cost / qty if qty > _ZERO else _ZERO
            lots_by_key[(tx.account_id, sym)].append(
                _OpenLot(
                    lot_id=tx.broker_tx_id or tx.fingerprint,
                    acquired_date=tx.tx_date,
                    original_qty=qty,
                    remaining_qty=qty,
                    cost_per_share=cost_per_share,
                )
            )
            continue

        if tx.tx_type == TransactionType.SELL:
            qty = tx.quantity or _ZERO
            gross = (
                abs(tx.net_amount)
                if tx.net_amount != _ZERO
                else (qty * (tx.price or _ZERO))
            )
            fees = tx.fees if tx.fees > _ZERO else _ZERO
            net_proceeds = max(_ZERO, gross - fees)

            if not is_taxable:
                if tx.tx_date.year == target_year and acct_type == AccountType.ROTH_IRA:
                    roth_ira_sell_count += 1
                    roth_ira_sell_proceeds += net_proceeds
                # Still consume IRA lots for cleanliness if symbol exists
                if sym and qty > _ZERO:
                    rem = qty
                    for lot in lots_by_key.get((tx.account_id, sym), []):
                        if rem <= _ZERO:
                            break
                        take = min(rem, lot.remaining_qty)
                        lot.remaining_qty -= take
                        rem -= take
                continue

            # Taxable sell: match FIFO lots (even for prior years to keep carry-in lots accurate)
            if not sym:
                if tx.tx_date.year == target_year:
                    realized_sales.append(
                        RealizedSaleRecord(
                            tx_date=tx.tx_date,
                            account_id=tx.account_id,
                            account_name=acct_name_map.get(tx.account_id, tx.account_id),
                            account_type=acct_type.value,
                            is_taxable=True,
                            symbol=None,
                            quantity=qty,
                            sell_price=tx.price,
                            gross_proceeds_usd=_q2(gross),
                            fees_usd=_q2(fees),
                            net_proceeds_usd=_q2(net_proceeds),
                            matched_quantity=_ZERO,
                            unmatched_quantity=qty,
                            cost_basis_usd=None,
                            realized_gain_loss_usd=None,
                            holding_term=HoldingTerm.UNKNOWN,
                            basis_status=CostBasisStatus.MISSING_SYMBOL,
                            broker_tx_id=tx.broker_tx_id,
                        )
                    )
                continue

            open_lots = lots_by_key.get((tx.account_id, sym), [])
            rem_to_sell = qty
            matched_qty = _ZERO
            matched_cost = _ZERO
            st_gl = _ZERO
            lt_gl = _ZERO
            weighted_days_num = _ZERO
            earliest_acq: date | None = None
            has_st = False
            has_lt = False
            consumed_lot_ids: set[str] = set()

            for lot in open_lots:
                if rem_to_sell <= _ZERO:
                    break
                if lot.remaining_qty <= _ZERO:
                    continue
                take = min(rem_to_sell, lot.remaining_qty)
                lot.remaining_qty -= take
                rem_to_sell -= take
                matched_qty += take
                consumed_lot_ids.add(lot.lot_id)

                lot_cost = take * lot.cost_per_share
                lot_proceeds = (net_proceeds * (take / qty)) if qty > _ZERO else _ZERO
                lot_gl = lot_proceeds - lot_cost
                matched_cost += lot_cost

                hold_days = max(0, (tx.tx_date - lot.acquired_date).days)
                weighted_days_num += take * Decimal(hold_days)
                if earliest_acq is None or lot.acquired_date < earliest_acq:
                    earliest_acq = lot.acquired_date

                if tx.tx_date > _add_one_year(lot.acquired_date):
                    lt_gl += lot_gl
                    has_lt = True
                else:
                    st_gl += lot_gl
                    has_st = True

            if tx.tx_date.year == target_year:
                unmatched_qty = max(_ZERO, qty - matched_qty)
                if matched_qty <= _ZERO:
                    basis_status = CostBasisStatus.UNMATCHED
                    cost_basis_out: Decimal | None = None
                    realized_gl_out: Decimal | None = None
                    term = HoldingTerm.UNKNOWN
                    avg_hold_days: int | None = None
                else:
                    basis_status = (
                        CostBasisStatus.MATCHED
                        if unmatched_qty <= _EPS
                        else CostBasisStatus.PARTIAL
                    )
                    cost_basis_out = _q2(matched_cost)
                    realized_gl_out = _q2(st_gl + lt_gl)
                    if has_st and has_lt:
                        term = HoldingTerm.MIXED
                    elif has_lt:
                        term = HoldingTerm.LONG_TERM
                    else:
                        term = HoldingTerm.SHORT_TERM
                    avg_hold_days = int((weighted_days_num / matched_qty).to_integral_value())

                sale_idx = len(realized_sales)
                realized_sales.append(
                    RealizedSaleRecord(
                        tx_date=tx.tx_date,
                        account_id=tx.account_id,
                        account_name=acct_name_map.get(tx.account_id, tx.account_id),
                        account_type=acct_type.value,
                        is_taxable=True,
                        symbol=sym,
                        quantity=qty,
                        sell_price=tx.price,
                        gross_proceeds_usd=_q2(gross),
                        fees_usd=_q2(fees),
                        net_proceeds_usd=_q2(net_proceeds),
                        matched_quantity=matched_qty,
                        unmatched_quantity=unmatched_qty if unmatched_qty > _EPS else _ZERO,
                        cost_basis_usd=cost_basis_out,
                        realized_gain_loss_usd=realized_gl_out,
                        short_term_gain_loss_usd=_q2(st_gl),
                        long_term_gain_loss_usd=_q2(lt_gl),
                        holding_term=term,
                        weighted_holding_days=avg_hold_days,
                        earliest_acquired_date=earliest_acq,
                        basis_status=basis_status,
                        broker_tx_id=tx.broker_tx_id,
                    )
                )

                # If realized loss, capture OTHER recent-30d lots in THIS account that remain open
                # (exclude consumed_lot_ids so partially selling a single lot never self-triggers)
                if realized_gl_out is not None and realized_gl_out < _ZERO:
                    lookback_start = tx.tx_date - timedelta(days=30)
                    surviving_recent_ids = {
                        lot.lot_id
                        for lot in open_lots
                        if lot.remaining_qty > _EPS
                        and lot.lot_id not in consumed_lot_ids
                        and lookback_start <= lot.acquired_date <= tx.tx_date
                    }
                    pending_wash_checks.append(
                        (sale_idx, tx.tx_date, tx.account_id, sym, surviving_recent_ids)
                    )

    if split_seen:
        data_warnings.append(
            "检测到拆股记录（SPLIT），已按比例调整 FIFO 成本批次，请以 1099-B 为准。"
        )

    # Wash Sale evaluation (IRC §1091 & Rev. Rul. 2008-5)
    wash_sale_count = 0
    wash_sale_ira_permanent_count = 0
    wash_sale_flagged_loss = _ZERO

    for sale_idx, sell_date, sell_acct_id, sym, surviving_recent_ids in pending_wash_checks:
        window_start = sell_date - timedelta(days=30)
        window_end = sell_date + timedelta(days=30)
        triggers: list[str] = []
        ira_perm = False

        for buy_tx in rh_buys_by_symbol.get(sym, []):
            if not (window_start <= buy_tx.tx_date <= window_end):
                continue
            buy_acct_type = acct_type_map.get(
                buy_tx.account_id, _infer_account_type(buy_tx.account_id)
            )
            buy_is_ira = buy_acct_type in _IRA_TYPES
            buy_id = buy_tx.broker_tx_id or buy_tx.fingerprint

            is_trigger = False
            reason_tag = ""
            if buy_tx.tx_date > sell_date:
                is_trigger = True
                reason_tag = f"{buy_tx.tx_date.isoformat()} 卖出后回补"
            elif buy_tx.account_id != sell_acct_id:
                is_trigger = True
                reason_tag = f"{buy_tx.tx_date.isoformat()} 跨账户买入"
            elif buy_id in surviving_recent_ids:
                is_trigger = True
                reason_tag = f"{buy_tx.tx_date.isoformat()} 同账户30天内仍有留存批次"

            if is_trigger:
                buy_acct_name = acct_name_map.get(buy_tx.account_id, buy_tx.account_id)
                if buy_is_ira:
                    ira_perm = True
                    triggers.append(f"{reason_tag} ({buy_acct_name}, IRA永久损失风险)")
                else:
                    triggers.append(f"{reason_tag} ({buy_acct_name})")

        if triggers:
            rec = realized_sales[sale_idx]
            rec.wash_sale_suspected = True
            rec.wash_sale_ira_permanent = ira_perm
            rec.wash_sale_note = "；".join(triggers[:3])
            wash_sale_count += 1
            if ira_perm:
                wash_sale_ira_permanent_count += 1
            if rec.realized_gain_loss_usd is not None and rec.realized_gain_loss_usd < _ZERO:
                wash_sale_flagged_loss += abs(rec.realized_gain_loss_usd)

    # Option contract FIFO pairing & worthless expiration (taxable Robinhood accounts only)
    option_txs.sort(
        key=lambda t: (
            t.tx_date,
            0 if _extract_option_code(t) in {"BTO", "STO"} else 1,
            t.broker_tx_id or t.fingerprint,
        )
    )
    opt_long_lots: dict[tuple[str, str], list[_OpenOptionLot]] = defaultdict(list)
    opt_short_lots: dict[tuple[str, str], list[_OpenOptionLot]] = defaultdict(list)
    option_records: list[OptionRealizedRecord] = []

    for otx in option_txs:
        otype = acct_type_map.get(otx.account_id, _infer_account_type(otx.account_id))
        if otype != AccountType.TAXABLE:
            continue
        code = _extract_option_code(otx)
        if code not in _OPTION_PREFIXES:
            continue
        contract = (otx.symbol or "").strip().upper()
        if not contract:
            continue
        qty = otx.quantity or _ZERO
        if qty <= _ZERO:
            continue
        abs_total = abs(otx.net_amount) if otx.net_amount != _ZERO else (
            qty * (otx.price or _ZERO) * Decimal("100")
        )
        prem_per_contract = abs_total / qty
        underlying, exp_dt, strike_px, cp_label = _parse_option_contract(contract)
        key = (otx.account_id, contract)
        acct_label = acct_name_map.get(otx.account_id, otx.account_id)

        if code == "BTO":
            opt_long_lots[key].append(_OpenOptionLot(otx.tx_date, qty, prem_per_contract))
        elif code == "STO":
            opt_short_lots[key].append(_OpenOptionLot(otx.tx_date, qty, prem_per_contract))
        elif code == "STC":
            rem = qty
            for lot in opt_long_lots.get(key, []):
                if rem <= _ZERO:
                    break
                if lot.remaining_qty <= _ZERO:
                    continue
                take = min(rem, lot.remaining_qty)
                lot.remaining_qty -= take
                rem -= take
                open_prem = take * lot.premium_per_contract
                close_prem = take * prem_per_contract
                if otx.tx_date.year == target_year:
                    option_records.append(
                        OptionRealizedRecord(
                            contract=contract,
                            underlying=underlying,
                            option_type=cp_label,
                            expiration_date=exp_dt,
                            strike_price=strike_px,
                            account_id=otx.account_id,
                            account_name=acct_label,
                            open_date=lot.open_date,
                            close_date=otx.tx_date,
                            close_reason="closed",
                            position_side="long",
                            quantity=take,
                            open_premium_usd=_q2(open_prem),
                            close_premium_usd=_q2(close_prem),
                            realized_gain_loss_usd=_q2(close_prem - open_prem),
                        )
                    )
        elif code == "BTC":
            rem = qty
            for lot in opt_short_lots.get(key, []):
                if rem <= _ZERO:
                    break
                if lot.remaining_qty <= _ZERO:
                    continue
                take = min(rem, lot.remaining_qty)
                lot.remaining_qty -= take
                rem -= take
                open_prem = take * lot.premium_per_contract
                close_prem = take * prem_per_contract
                if otx.tx_date.year == target_year:
                    option_records.append(
                        OptionRealizedRecord(
                            contract=contract,
                            underlying=underlying,
                            option_type=cp_label,
                            expiration_date=exp_dt,
                            strike_price=strike_px,
                            account_id=otx.account_id,
                            account_name=acct_label,
                            open_date=lot.open_date,
                            close_date=otx.tx_date,
                            close_reason="closed",
                            position_side="short",
                            quantity=take,
                            open_premium_usd=_q2(open_prem),
                            close_premium_usd=_q2(close_prem),
                            realized_gain_loss_usd=_q2(open_prem - close_prem),
                        )
                    )

    # Expired unclosed option contracts -> treat as worthless expiration (short-term)
    for side_label, lots_map in (("long", opt_long_lots), ("short", opt_short_lots)):
        for (aid, contract), open_opt_lots in lots_map.items():
            underlying, exp_dt, strike_px, cp_label = _parse_option_contract(contract)
            if exp_dt is None or exp_dt >= cutoff_date or exp_dt.year != target_year:
                continue
            acct_label = acct_name_map.get(aid, aid)
            for lot in open_opt_lots:
                if lot.remaining_qty <= _EPS:
                    continue
                open_prem = lot.remaining_qty * lot.premium_per_contract
                gl = -open_prem if side_label == "long" else open_prem
                option_records.append(
                    OptionRealizedRecord(
                        contract=contract,
                        underlying=underlying,
                        option_type=cp_label,
                        expiration_date=exp_dt,
                        strike_price=strike_px,
                        account_id=aid,
                        account_name=acct_label,
                        open_date=lot.open_date,
                        close_date=exp_dt,
                        close_reason="expired",
                        position_side=side_label,
                        quantity=lot.remaining_qty,
                        open_premium_usd=_q2(open_prem),
                        close_premium_usd=_ZERO,
                        realized_gain_loss_usd=_q2(gl),
                        note="按到期作废结转短期盈亏；若发生行权/指派请核对 1099-B",
                    )
                )

    option_records.sort(key=lambda r: (r.close_date, r.contract))
    option_closed_count = sum(1 for r in option_records if r.close_reason == "closed")
    option_expired_count = sum(1 for r in option_records if r.close_reason == "expired")
    option_realized_gl = _q2(sum((r.realized_gain_loss_usd for r in option_records), _ZERO))
    if option_expired_count > 0:
        data_warnings.append(
            f"{target_year} 年有 {option_expired_count} 笔期权合约已过到期日且无平仓单，"
            "已按到期作废估算（若实际发生行权/指派，请以 1099-B 为准）。"
        )

    # Aggregate YTD realized sale metrics (stocks/ETFs)
    ytd_sell_count = len(realized_sales)
    ytd_gross_proceeds = sum((r.gross_proceeds_usd for r in realized_sales), _ZERO)
    ytd_fees = sum((r.fees_usd for r in realized_sales), _ZERO)
    ytd_net_proceeds = sum((r.net_proceeds_usd for r in realized_sales), _ZERO)

    ytd_matched_proceeds = _ZERO
    ytd_unmatched_proceeds = _ZERO
    ytd_matched_cost_basis = _ZERO
    realized_st_raw = _ZERO
    realized_lt_raw = _ZERO
    ws_disallowed_st = _ZERO
    ws_disallowed_lt = _ZERO
    gross_realized_gains = _ZERO
    gross_realized_losses = _ZERO
    missing_symbol_sell_count = 0
    unmatched_sell_count = 0

    sym_buckets: dict[str, dict[str, Decimal | int]] = {}
    for rec in realized_sales:
        if rec.basis_status == CostBasisStatus.MISSING_SYMBOL:
            missing_symbol_sell_count += 1
        elif rec.basis_status in {CostBasisStatus.UNMATCHED, CostBasisStatus.PARTIAL}:
            unmatched_sell_count += 1

        if rec.quantity > _ZERO and rec.matched_quantity > _ZERO:
            matched_proc = rec.net_proceeds_usd * (rec.matched_quantity / rec.quantity)
        else:
            matched_proc = _ZERO
        unmatched_proc = max(_ZERO, rec.net_proceeds_usd - matched_proc)
        ytd_matched_proceeds += matched_proc
        ytd_unmatched_proceeds += unmatched_proc

        if rec.cost_basis_usd is not None:
            ytd_matched_cost_basis += rec.cost_basis_usd
        realized_st_raw += rec.short_term_gain_loss_usd
        realized_lt_raw += rec.long_term_gain_loss_usd
        if rec.wash_sale_suspected:
            if rec.short_term_gain_loss_usd < _ZERO:
                ws_disallowed_st += abs(rec.short_term_gain_loss_usd)
            if rec.long_term_gain_loss_usd < _ZERO:
                ws_disallowed_lt += abs(rec.long_term_gain_loss_usd)

        if rec.realized_gain_loss_usd is not None:
            if rec.realized_gain_loss_usd > _ZERO:
                gross_realized_gains += rec.realized_gain_loss_usd
            elif rec.realized_gain_loss_usd < _ZERO:
                gross_realized_losses += rec.realized_gain_loss_usd

        sym_label = rec.symbol or "UNKNOWN"
        bucket = sym_buckets.setdefault(
            sym_label,
            {
                "sell_count": 0,
                "qty": _ZERO,
                "net_proc": _ZERO,
                "cost": _ZERO,
                "st": _ZERO,
                "lt": _ZERO,
                "unmatched_proc": _ZERO,
                "wash": 0,
            },
        )
        bucket["sell_count"] = int(bucket["sell_count"]) + 1
        bucket["qty"] = Decimal(bucket["qty"]) + rec.quantity
        bucket["net_proc"] = Decimal(bucket["net_proc"]) + rec.net_proceeds_usd
        bucket["cost"] = Decimal(bucket["cost"]) + (rec.cost_basis_usd or _ZERO)
        bucket["st"] = Decimal(bucket["st"]) + rec.short_term_gain_loss_usd
        bucket["lt"] = Decimal(bucket["lt"]) + rec.long_term_gain_loss_usd
        bucket["unmatched_proc"] = Decimal(bucket["unmatched_proc"]) + unmatched_proc
        if rec.wash_sale_suspected:
            bucket["wash"] = int(bucket["wash"]) + 1

    # Add option realized P&L into short-term pool and symbol rollup
    realized_st_raw += option_realized_gl
    for orec in option_records:
        if orec.realized_gain_loss_usd > _ZERO:
            gross_realized_gains += orec.realized_gain_loss_usd
        elif orec.realized_gain_loss_usd < _ZERO:
            gross_realized_losses += orec.realized_gain_loss_usd
        opt_sym = f"{orec.underlying} (OPT)"
        obucket = sym_buckets.setdefault(
            opt_sym,
            {
                "sell_count": 0,
                "qty": _ZERO,
                "net_proc": _ZERO,
                "cost": _ZERO,
                "st": _ZERO,
                "lt": _ZERO,
                "unmatched_proc": _ZERO,
                "wash": 0,
            },
        )
        obucket["sell_count"] = int(obucket["sell_count"]) + 1
        obucket["qty"] = Decimal(obucket["qty"]) + orec.quantity
        obucket["net_proc"] = Decimal(obucket["net_proc"]) + orec.close_premium_usd
        obucket["cost"] = Decimal(obucket["cost"]) + orec.open_premium_usd
        obucket["st"] = Decimal(obucket["st"]) + orec.realized_gain_loss_usd

    if missing_symbol_sell_count > 0:
        data_warnings.append(
            f"{target_year} 年有 {missing_symbol_sell_count} 笔应税卖出"
            "缺少股票代码（symbol=NULL），无法匹配历史 FIFO 成本。"
        )
    if missing_symbol_buy_count > 0:
        data_warnings.append(
            f"{target_year} 年有 {missing_symbol_buy_count} 笔买入缺少股票代码（symbol=NULL），"
            "可能影响成本匹配与洗售检查。"
        )
    if unmatched_sell_count > 0:
        data_warnings.append(
            f"{target_year} 年有 {unmatched_sell_count} 笔卖出缺少完整历史买入批次，"
            "未匹配部分绝不按 $0 成本虚增盈利。"
        )

    basis_coverage_pct = (
        ((ytd_matched_proceeds / ytd_net_proceeds) * Decimal("100")).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP
        )
        if ytd_net_proceeds > _ZERO
        else (Decimal("100.0") if ytd_sell_count == 0 else _ZERO)
    )
    has_incomplete_data = bool(
        missing_symbol_sell_count > 0
        or missing_symbol_buy_count > 0
        or unmatched_sell_count > 0
        or taxable_missing_tx
        or (ytd_sell_count > 0 and basis_coverage_pct < Decimal("95.0"))
    )

    # Strict conservative wash-sale disallowance: flagged losses do NOT offset current-year gains
    stock_net_raw = _q2(realized_st_raw - option_realized_gl + realized_lt_raw)
    raw_net_realized = _q2(realized_st_raw + realized_lt_raw)
    wash_sale_disallowed_loss = _q2(ws_disallowed_st + ws_disallowed_lt)
    realized_st = _q2(realized_st_raw + ws_disallowed_st)
    realized_lt = _q2(realized_lt_raw + ws_disallowed_lt)
    net_realized = _q2(realized_st + realized_lt)

    # IRS Schedule D Netting (using wash-sale-adjusted conservative numbers)
    if realized_st >= _ZERO and realized_lt >= _ZERO:
        taxable_st, taxable_lt = realized_st, realized_lt
    elif realized_st < _ZERO and realized_lt > _ZERO:
        combined = realized_st + realized_lt
        taxable_st, taxable_lt = (_ZERO, combined) if combined > _ZERO else (_ZERO, _ZERO)
    elif realized_lt < _ZERO and realized_st > _ZERO:
        combined = realized_st + realized_lt
        taxable_st, taxable_lt = (combined, _ZERO) if combined > _ZERO else (_ZERO, _ZERO)
    else:
        taxable_st, taxable_lt = _ZERO, _ZERO

    cf_used_st = min(taxable_st, carryforward_usd)
    taxable_st_after_cf = taxable_st - cf_used_st
    cf_rem = carryforward_usd - cf_used_st
    cf_used_lt = min(taxable_lt, cf_rem)
    taxable_lt_after_cf = taxable_lt - cf_used_lt

    net_taxable_after_cf = _q2(net_realized - carryforward_usd)
    estimated_tax_owed = _q2(taxable_st_after_cf * st_rate + taxable_lt_after_cf * lt_rate)

    if net_taxable_after_cf < _ZERO:
        net_loss_abs = abs(net_taxable_after_cf)
        ordinary_used = min(net_loss_abs, annual_deduction)
        remaining_3k_headroom = max(_ZERO, annual_deduction - ordinary_used)
        projected_cf_next = max(_ZERO, net_loss_abs - annual_deduction)
        loss_harvest_break_even = _ZERO
        loss_harvest_for_max_3k = remaining_3k_headroom
        tax_free_gain_budget = projected_cf_next
    else:
        ordinary_used = _ZERO
        remaining_3k_headroom = annual_deduction
        projected_cf_next = _ZERO
        loss_harvest_break_even = net_taxable_after_cf
        loss_harvest_for_max_3k = net_taxable_after_cf + annual_deduction
        tax_free_gain_budget = _ZERO

    # Scan open Robinhood taxable positions for unrealized gains/losses & harvest candidates
    total_unrealized_gains = _ZERO
    total_unrealized_losses = _ZERO
    prohibited_unrealized_losses = _ZERO
    prohibited_unrealized_gains = _ZERO
    prohibited_gain_symbols: list[tuple[str, Decimal]] = []
    harvest_candidates: list[HarvestCandidate] = []
    safe_rebuy_after = effective_as_of + timedelta(days=31)
    prospective_lookback = effective_as_of - timedelta(days=30)

    has_st_or_headroom = taxable_st_after_cf > _ZERO or remaining_3k_headroom > _ZERO
    marginal_harvest_rate = st_rate if has_st_or_headroom else lt_rate

    for pos in snapshot.positions:
        if pos.broker != Broker.ROBINHOOD:
            continue
        atype = acct_type_map.get(pos.account_id, pos.account_type)
        if atype != AccountType.TAXABLE:
            continue
        sym = pos.symbol.upper()
        pnl_usd, pnl_pct = _calc_position_pnl(
            market_value=pos.market_value,
            quantity=pos.quantity,
            average_cost=pos.average_cost,
            explicit_pnl=pos.unrealized_pnl,
        )
        if pnl_usd is None:
            continue

        is_prohibited = sym in prohibited_syms
        is_core = sym in core_etfs
        if pnl_usd > _ZERO:
            total_unrealized_gains += pnl_usd
            if is_prohibited:
                prohibited_unrealized_gains += pnl_usd
                prohibited_gain_symbols.append((sym, pnl_usd))
            continue

        if pnl_usd < _ZERO:
            total_unrealized_losses += pnl_usd
            if is_prohibited:
                prohibited_unrealized_losses += pnl_usd

        loss_abs = abs(pnl_usd)
        qualifies = (is_prohibited and loss_abs > Decimal("10")) or (
            not is_prohibited and loss_abs >= min_harvest_loss
        )
        if not qualifies:
            continue

        if is_prohibited:
            prio_rank, prio_label = 1, "P1 禁止资产"
        elif not is_core:
            prio_rank, prio_label = 2, "P2 卫星个股/非核心"
        else:
            prio_rank, prio_label = 3, "P3 Core ETF"

        recent_buys = [
            b
            for b in rh_buys_by_symbol.get(sym, [])
            if prospective_lookback <= b.tx_date <= effective_as_of
        ]
        ws_risk = bool(recent_buys)
        ws_reasons: list[str] = []
        if recent_buys:
            latest_buy = max(recent_buys, key=lambda b: b.tx_date)
            buy_is_ira = acct_type_map.get(latest_buy.account_id) in _IRA_TYPES
            acct_tag = (
                "IRA账户"
                if buy_is_ira
                else acct_name_map.get(latest_buy.account_id, latest_buy.account_id)
            )
            ws_reasons.append(f"近30天({latest_buy.tx_date.isoformat()})在{acct_tag}有买入")

        other_rh_accts = sorted(
            aid for aid in rh_held_accounts_by_symbol.get(sym, set()) if aid != pos.account_id
        )
        other_rh_labels = [acct_name_map.get(aid, aid) for aid in other_rh_accts]
        if other_rh_accts:
            has_ira_overlap = any(acct_type_map.get(a) in _IRA_TYPES for a in other_rh_accts)
            ira_note = "(含IRA永久洗售风险)" if has_ira_overlap else ""
            ws_reasons.append(
                f"RH其他账户亦持有：{', '.join(other_rh_labels)}{ira_note}，留意DRIP/定投"
            )

        cross_fidelity = sym in fidelity_symbols
        if cross_fidelity:
            ws_reasons.append("Fidelity 亦有持仓，跨券商注意避免30天内买入/DRIP")

        est_term = _estimate_holding_term_from_lots(
            lots_by_key.get((pos.account_id, sym), []), effective_as_of
        )
        harvest_candidates.append(
            HarvestCandidate(
                account_id=pos.account_id,
                account_name=acct_name_map.get(pos.account_id, pos.account_id),
                symbol=sym,
                is_prohibited=is_prohibited,
                is_core_etf=is_core,
                priority_rank=prio_rank,
                priority_label=prio_label,
                quantity=pos.quantity or _ZERO,
                average_cost=pos.average_cost,
                market_price=pos.market_price,
                market_value_usd=_q2(pos.market_value),
                unrealized_loss_usd=_q2(pnl_usd),
                unrealized_loss_pct=pnl_pct,
                estimated_holding_term=est_term,
                estimated_tax_saving_usd=_q2(loss_abs * marginal_harvest_rate),
                wash_sale_risk=ws_risk,
                wash_sale_risk_reason="；".join(ws_reasons),
                cross_broker_held_in_fidelity=cross_fidelity,
                cross_rh_held_accounts=other_rh_labels,
                safe_rebuy_after=safe_rebuy_after,
                suggested_replacement=_suggested_replacement(
                    sym, is_prohibited=is_prohibited, is_core_etf=is_core
                ),
            )
        )

    harvest_candidates.sort(key=lambda c: (c.priority_rank, c.unrealized_loss_usd))

    # Max potential tax saving waterfall
    avail_loss = abs(total_unrealized_losses)
    offset_st = min(avail_loss, taxable_st_after_cf)
    avail_loss -= offset_st
    offset_lt = min(avail_loss, taxable_lt_after_cf)
    avail_loss -= offset_lt
    offset_3k = min(avail_loss, remaining_3k_headroom)
    max_potential_saving = _q2(offset_st * st_rate + offset_lt * lt_rate + offset_3k * st_rate)

    # Integrated Paired Tax Plan: P1 prohibited losers -> P2 satellite losers -> tax-free gains
    p1_losers = [c for c in harvest_candidates if c.priority_rank == 1]
    p2_losers = [c for c in harvest_candidates if c.priority_rank == 2]
    proh_loss_picked = _ZERO
    sat_loss_picked = _ZERO
    loss_syms_picked: list[str] = []
    for cand in p1_losers:
        proh_loss_picked += abs(cand.unrealized_loss_usd)
        loss_syms_picked.append(cand.symbol)

    total_picked_loss = proh_loss_picked
    for cand in p2_losers:
        if total_picked_loss >= loss_harvest_for_max_3k:
            break
        sat_loss_picked += abs(cand.unrealized_loss_usd)
        total_picked_loss += abs(cand.unrealized_loss_usd)
        loss_syms_picked.append(cand.symbol)

    paired_tax_plan: PairedTaxPlan | None = None
    if total_picked_loss > _ZERO:
        after_harvest_net = net_taxable_after_cf - total_picked_loss
        if after_harvest_net < _ZERO:
            ord_ded = min(abs(after_harvest_net), annual_deduction)
            excess_for_gains = max(_ZERO, abs(after_harvest_net) - annual_deduction)
        else:
            ord_ded = _ZERO
            excess_for_gains = _ZERO

        prohibited_gain_symbols.sort(key=lambda pair: pair[1], reverse=True)
        gains_unlocked_amt = _ZERO
        gains_unlocked_syms: list[str] = []
        if excess_for_gains > _ZERO and prohibited_gain_symbols:
            for g_sym, g_amt in prohibited_gain_symbols:
                if gains_unlocked_amt + g_amt <= excess_for_gains:
                    gains_unlocked_amt += g_amt
                    gains_unlocked_syms.append(f"{g_sym}(+${g_amt:,.0f})")
                elif gains_unlocked_amt < excess_for_gains:
                    part = _q2(excess_for_gains - gains_unlocked_amt)
                    gains_unlocked_amt += part
                    gains_unlocked_syms.append(f"{g_sym}(可免税卖+${part:,.0f})")
                    break

        final_net_loss_after_gains = max(_ZERO, abs(after_harvest_net) - gains_unlocked_amt)
        final_cf = max(_ZERO, final_net_loss_after_gains - annual_deduction)
        # Estimate tax savings waterfall for this paired plan
        plan_avail = total_picked_loss
        plan_st_off = min(plan_avail, taxable_st_after_cf)
        plan_avail -= plan_st_off
        plan_lt_off = min(plan_avail, taxable_lt_after_cf)
        plan_avail -= plan_lt_off
        plan_3k_off = min(plan_avail, remaining_3k_headroom)
        plan_save = _q2(
            plan_st_off * st_rate
            + plan_lt_off * lt_rate
            + plan_3k_off * st_rate
            + gains_unlocked_amt * lt_rate
        )
        unlock_txt = (
            f"；剩余超额亏损可顺手免税清仓盈利禁止资产：{', '.join(gains_unlocked_syms)}"
            if gains_unlocked_syms
            else ""
        )
        paired_tax_plan = PairedTaxPlan(
            summary=(
                f"建议先卖亏损标的（{', '.join(dict.fromkeys(loss_syms_picked))}，"
                f"浮亏合计 ${_q2(total_picked_loss):,.2f}）"
                f"用满 ${_q2(ord_ded):,.0f} 普通收入抵扣{unlock_txt}。"
            ),
            prohibited_loss_harvested_usd=_q2(proh_loss_picked),
            satellite_loss_harvested_usd=_q2(sat_loss_picked),
            total_loss_harvested_usd=_q2(total_picked_loss),
            prohibited_gains_offset_usd=_q2(gains_unlocked_amt),
            ordinary_deduction_usd=_q2(ord_ded),
            projected_carryforward_usd=_q2(final_cf),
            net_estimated_tax_saving_usd=plan_save,
            loss_symbols=list(dict.fromkeys(loss_syms_picked)),
            gain_symbols_unlocked=gains_unlocked_syms,
        )

    # FIFO remaining shares vs snapshot quantity drift detection (catches splits / transfers)
    fifo_drifts: list[FifoPositionDrift] = []
    if missing_symbol_buy_count == 0 and missing_symbol_sell_count == 0:
        for (aid, sym), snap_qty in sorted(snapshot_qty_by_acct_sym.items()):
            if aid not in taxable_with_tx:
                continue
            fifo_qty = sum(
                (lot.remaining_qty for lot in lots_by_key.get((aid, sym), [])), _ZERO
            )
            delta = fifo_qty - snap_qty
            rel_diff = (abs(delta) / snap_qty) if snap_qty > _ZERO else _ZERO
            if abs(delta) > Decimal("0.01") and rel_diff > Decimal("0.01"):
                fifo_drifts.append(
                    FifoPositionDrift(
                        account_id=aid,
                        account_name=acct_name_map.get(aid, aid),
                        symbol=sym,
                        fifo_qty=fifo_qty.quantize(Decimal("0.0001")),
                        snapshot_qty=snap_qty.quantize(Decimal("0.0001")),
                        delta_qty=delta.quantize(Decimal("0.0001")),
                        note="可能存在拆股/合股、转入或漏同步历史订单，请以 1099-B 为准",
                    )
                )
    if fifo_drifts:
        drift_syms = ", ".join(dict.fromkeys(d.symbol for d in fifo_drifts[:5]))
        data_warnings.append(
            f"检测到 {len(fifo_drifts)} 处 FIFO 剩余股数与当前持仓快照不一致（{drift_syms}），"
            "可能源于拆股/合股或历史转入，请以 1099-B 成本为准。"
        )

    # Approaching long-term lots (only taxable Robinhood open FIFO lots with unrealized gain)
    mkt_price_by_acct_sym: dict[tuple[str, str], Decimal] = {}
    for pos in snapshot.positions:
        if pos.broker == Broker.ROBINHOOD and pos.market_price is not None:
            mkt_price_by_acct_sym[(pos.account_id, pos.symbol.upper())] = pos.market_price

    approaching_lots: list[ApproachingLongTermLot] = []
    rate_diff = max(_ZERO, st_rate - lt_rate)
    for (aid, sym), open_lots in lots_by_key.items():
        if acct_type_map.get(aid) != AccountType.TAXABLE:
            continue
        mkt_px = mkt_price_by_acct_sym.get((aid, sym))
        if mkt_px is None:
            continue
        for lot in open_lots:
            if lot.remaining_qty <= _EPS or mkt_px <= lot.cost_per_share:
                continue
            becomes_lt_on = _add_one_year(lot.acquired_date) + timedelta(days=1)
            days_rem = (becomes_lt_on - effective_as_of).days
            if 0 < days_rem <= tax_cfg.lt_approaching_window_days:
                cost_usd = _q2(lot.remaining_qty * lot.cost_per_share)
                curr_usd = _q2(lot.remaining_qty * mkt_px)
                gain_usd = _q2(curr_usd - cost_usd)
                if gain_usd > _ZERO:
                    approaching_lots.append(
                        ApproachingLongTermLot(
                            account_id=aid,
                            account_name=acct_name_map.get(aid, aid),
                            symbol=sym,
                            acquired_date=lot.acquired_date,
                            becomes_long_term_on=becomes_lt_on,
                            days_remaining=days_rem,
                            quantity=lot.remaining_qty,
                            cost_basis_usd=cost_usd,
                            current_value_usd=curr_usd,
                            unrealized_gain_usd=gain_usd,
                            estimated_rate_savings_usd=_q2(gain_usd * rate_diff),
                        )
                    )
    approaching_lots.sort(key=lambda item: (item.days_remaining, -item.unrealized_gain_usd))

    # Build symbol summaries
    symbol_summaries = [
        SymbolYtdTaxSummary(
            symbol=sym,
            sell_count=int(b["sell_count"]),
            total_quantity_sold=Decimal(b["qty"]),
            net_proceeds_usd=_q2(Decimal(b["net_proc"])),
            matched_cost_basis_usd=_q2(Decimal(b["cost"])),
            short_term_gain_loss_usd=_q2(Decimal(b["st"])),
            long_term_gain_loss_usd=_q2(Decimal(b["lt"])),
            total_realized_gain_loss_usd=_q2(Decimal(b["st"]) + Decimal(b["lt"])),
            unmatched_proceeds_usd=_q2(Decimal(b["unmatched_proc"])),
            wash_sale_count=int(b["wash"]),
        )
        for sym, b in sym_buckets.items()
    ]
    symbol_summaries.sort(key=lambda s: s.net_proceeds_usd, reverse=True)

    # Smart Email Noise-Reduction Trigger (expand in Jan-Oct only on notable events)
    in_year_end = 0 <= days_left <= tax_cfg.year_end_countdown_days
    recent_cutoff = effective_as_of - timedelta(days=7)
    has_recent_sale = any(
        recent_cutoff <= r.tx_date <= effective_as_of for r in realized_sales
    ) or any(recent_cutoff <= o.close_date <= effective_as_of for o in option_records)
    has_imminent_lt = any(lot.days_remaining <= 30 for lot in approaching_lots)

    expand_reasons: list[str] = []
    if in_year_end:
        expand_reasons.append(f"年底省税窗口（距年底 {days_left} 天）")
    if has_recent_sale:
        expand_reasons.append("近 7 天内有新卖出/期权平仓")
    if wash_sale_count > 0:
        expand_reasons.append(f"疑似洗售 {wash_sale_count} 笔")
    if has_imminent_lt:
        expand_reasons.append("有盈利批次 ≤30 天满 1 年")
    if has_incomplete_data:
        expand_reasons.append("数据待补齐")
    should_expand_in_email = bool(expand_reasons)

    # Prioritized Tax-Saving Action Builder
    actions: list[TaxSavingAction] = []

    if has_incomplete_data:
        parts: list[str] = []
        if missing_symbol_sell_count > 0 or missing_symbol_buy_count > 0:
            parts.append(
                f"缺少股票代码的订单（卖出 {missing_symbol_sell_count} 笔 / "
                f"买入 {missing_symbol_buy_count} 笔）"
            )
        if unmatched_sell_count > 0:
            parts.append(f"缺少历史买入批次的卖出 {unmatched_sell_count} 笔")
        if taxable_missing_tx:
            names = "、".join(acct_name_map.get(a, a) for a in taxable_missing_tx)
            parts.append(f"未同步流水的应税账户（{names}）")
        if not parts and ytd_sell_count > 0 and basis_coverage_pct < Decimal("95.0"):
            parts.append(f"成本覆盖率偏低（{basis_coverage_pct}%）")
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.HIGH,
                code="DATA_SYNC_REQUIRED",
                title="先补齐 Robinhood 交易流水与股票代码",
                detail=(
                    f"检测到 {'；'.join(parts)}。"
                    "请在本机终端运行 `uv run python -m investment_agent sync-robinhood "
                    "--backend robin-stocks --save-supabase --live-prices` 自动修复。"
                ),
            )
        )

    if wash_sale_count > 0:
        ira_msg = (
            f"其中 {wash_sale_ira_permanent_count} 笔疑似触发 IRA 跨账户洗售（损失可能永久失效）。"
            if wash_sale_ira_permanent_count > 0
            else ""
        )
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.HIGH,
                code="WASH_SALE_WARNING",
                title=f"疑似触发 {wash_sale_count} 笔洗售（Wash Sale，保守已剔除抵扣）",
                impact_usd=wash_sale_disallowed_loss,
                detail=(
                    f"保守口径下已暂不计入当年亏损抵扣 ${_q2(wash_sale_disallowed_loss):,.2f}。"
                    f"{ira_msg}报税时请逐笔核对 Robinhood 1099-B 第 1g 栏调整额。"
                ),
            )
        )

    suggesting_harvest = False
    if loss_harvest_break_even > _ZERO and harvest_candidates:
        suggesting_harvest = True
        picked: list[str] = []
        acc_loss = _ZERO
        for cand in harvest_candidates:
            picked.append(f"{cand.symbol}(${abs(cand.unrealized_loss_usd):,.0f})")
            acc_loss += abs(cand.unrealized_loss_usd)
            if acc_loss >= loss_harvest_break_even:
                break
        est_offset_save = _q2(
            min(loss_harvest_break_even, abs(total_unrealized_losses)) * marginal_harvest_rate
        )
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.HIGH,
                code="OFFSET_REALIZED_GAINS",
                title=f"收割浮亏抵消今年已实现盈利 ${_q2(loss_harvest_break_even):,.2f}",
                impact_usd=est_offset_save,
                detail=(
                    f"优先考虑卖出：{', '.join(picked)}（优先清理禁止资产，合计覆盖 "
                    f"${_q2(acc_loss):,.2f} 浮亏），可避免当年多缴约 ${est_offset_save:,.2f} 税款。"
                ),
            )
        )

    if remaining_3k_headroom > _ZERO and harvest_candidates:
        suggesting_harvest = True
        p1_proh = [c for c in harvest_candidates if c.is_prohibited]
        pool_list = p1_proh if p1_proh else harvest_candidates
        top_names = ", ".join(
            f"{c.symbol}(-${abs(c.unrealized_loss_usd):,.0f})" for c in pool_list[:4]
        )
        est_3k_save = _q2(
            min(remaining_3k_headroom, abs(total_unrealized_losses)) * st_rate
        )
        code = "HARVEST_PROHIBITED_LOSERS" if p1_proh else "MAX_3K_DEDUCTION"
        title = (
            f"年底前优先收割禁止资产浮亏，用满 ${annual_deduction:,.0f} 普通收入抵扣"
            if p1_proh
            else f"仍有 ${_q2(remaining_3k_headroom):,.2f} 普通收入抵扣空间可用"
        )
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.HIGH if in_year_end else TaxActionPriority.MEDIUM,
                code=code,
                title=title,
                impact_usd=est_3k_save,
                detail=(
                    f"推荐优先处理：{top_names}。距 {target_year} 年底剩余 {days_left} 天"
                    f"（参考最后交易日 {last_trading_day.isoformat()}），预计直接省现金税约 "
                    f"${est_3k_save:,.2f}，超额亏损可无限期结转。"
                ),
            )
        )

    if paired_tax_plan is not None and paired_tax_plan.prohibited_gains_offset_usd > _ZERO:
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.MEDIUM,
                code="TAX_FREE_PROHIBITED_CLEANUP",
                title=(
                    f"一体化配对：顺手免税清理盈利禁止资产 "
                    f"${paired_tax_plan.prohibited_gains_offset_usd:,.2f}"
                ),
                impact_usd=_q2(paired_tax_plan.prohibited_gains_offset_usd * lt_rate),
                detail=paired_tax_plan.summary,
            )
        )
    elif tax_free_gain_budget > _ZERO and prohibited_unrealized_gains > _ZERO:
        prohibited_gain_symbols.sort(key=lambda pair: pair[1], reverse=True)
        g_list = ", ".join(f"{sym}(+${amt:,.0f})" for sym, amt in prohibited_gain_symbols[:4])
        budget_note = min(tax_free_gain_budget, prohibited_unrealized_gains)
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.MEDIUM,
                code="TAX_FREE_PROHIBITED_CLEANUP",
                title=f"可用 ${_q2(tax_free_gain_budget):,.2f} 免税额度顺手清理盈利禁止资产",
                impact_usd=_q2(budget_note * lt_rate),
                detail=(
                    f"在不牺牲当年 ${annual_deduction:,.0f} 普通收入抵扣的前提下，"
                    f"可免税卖出盈利禁止标的：{g_list}"
                    f"（盈利合计 ${_q2(prohibited_unrealized_gains):,.2f}）。"
                ),
            )
        )

    if approaching_lots:
        lot_str = ", ".join(
            f"{lot.symbol}({lot.days_remaining}天后满1年, +${lot.unrealized_gain_usd:,.0f})"
            for lot in approaching_lots[:3]
        )
        tot_rate_save = sum((lot.estimated_rate_savings_usd for lot in approaching_lots), _ZERO)
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.MEDIUM,
                code="HOLD_FOR_LONG_TERM",
                title=f"{len(approaching_lots)} 笔盈利批次即将满 1 年转长期税率",
                impact_usd=_q2(tot_rate_save),
                detail=(
                    f"除非基本面恶化，建议暂缓卖出以享受较低长期税率：{lot_str}，"
                    f"估计可省税差约 ${_q2(tot_rate_save):,.2f}。"
                ),
            )
        )

    if suggesting_harvest:
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.INFO,
                code="WASH_SALE_CHECKLIST",
                title=f"收割浮亏防洗售清单（{safe_rebuy_after.isoformat()} 后再回补）",
                detail=(
                    "卖出前请暂停对应标的的定投/DRIP 自动再投；30天内勿在 Robinhood 应税、Roth IRA "
                    "或 Fidelity 账户买入实质相同标的；所得现金可直接补欠配核心 ETF 或 SGOV。"
                ),
            )
        )

    if estimated_tax_owed >= Decimal("500"):
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.MEDIUM,
                code="ESTIMATED_TAX_RESERVE",
                title=f"预留预计税款缓冲约 ${_q2(estimated_tax_owed):,.2f}",
                impact_usd=_q2(estimated_tax_owed),
                detail=(
                    "按当前已实现收益与设定边际税率估算，建议提前预留现金或 SGOV "
                    "以防报税季被动卖股，并留意 IRS 预估税安全港规则。"
                ),
            )
        )

    if not actions:
        actions.append(
            TaxSavingAction(
                priority=TaxActionPriority.INFO,
                code="ALL_CLEAR",
                title="当前税务状况健康，无需紧急操作",
                detail=(
                    f"{target_year} 年无待处理洗售或急迫抵税需求，"
                    "维持纯欠配定投纪律，避免无意义卖出产生应税事件。"
                ),
            )
        )

    return RobinhoodTaxReport(
        tax_year=target_year,
        as_of_date=effective_as_of,
        days_left_in_tax_year=days_left,
        last_trading_day_hint=last_trading_day,
        taxable_account_ids=taxable_acct_ids,
        taxable_account_names=taxable_acct_names,
        taxable_accounts_with_tx_history=taxable_with_tx,
        taxable_accounts_missing_tx_history=taxable_missing_tx,
        roth_ira_sell_count=roth_ira_sell_count,
        roth_ira_sell_proceeds_usd=_q2(roth_ira_sell_proceeds),
        ytd_sell_count=ytd_sell_count,
        ytd_gross_proceeds_usd=_q2(ytd_gross_proceeds),
        ytd_fees_usd=_q2(ytd_fees),
        ytd_net_proceeds_usd=_q2(ytd_net_proceeds),
        ytd_matched_proceeds_usd=_q2(ytd_matched_proceeds),
        ytd_unmatched_proceeds_usd=_q2(ytd_unmatched_proceeds),
        basis_coverage_pct=basis_coverage_pct,
        ytd_matched_cost_basis_usd=_q2(ytd_matched_cost_basis),
        stock_net_realized_gain_loss_usd=stock_net_raw,
        option_closed_count=option_closed_count,
        option_expired_count=option_expired_count,
        option_realized_gain_loss_usd=option_realized_gl,
        realized_st_gain_loss_usd=realized_st,
        realized_lt_gain_loss_usd=realized_lt,
        raw_net_realized_gain_loss_usd=raw_net_realized,
        net_realized_gain_loss_usd=net_realized,
        gross_realized_gains_usd=_q2(gross_realized_gains),
        gross_realized_losses_usd=_q2(gross_realized_losses),
        prior_year_loss_carryforward_usd=_q2(carryforward_usd),
        net_taxable_gain_after_carryforward_usd=net_taxable_after_cf,
        ytd_taxable_dividends_usd=_q2(ytd_taxable_dividends),
        wash_sale_count=wash_sale_count,
        wash_sale_ira_permanent_count=wash_sale_ira_permanent_count,
        wash_sale_flagged_loss_usd=_q2(wash_sale_flagged_loss),
        wash_sale_disallowed_loss_usd=wash_sale_disallowed_loss,
        short_term_tax_rate_pct=st_rate_pct,
        long_term_tax_rate_pct=lt_rate_pct,
        annual_ordinary_loss_deduction_usd=_q2(annual_deduction),
        estimated_tax_owed_usd=estimated_tax_owed,
        ordinary_income_deduction_used_usd=_q2(ordinary_used),
        remaining_3k_deduction_headroom_usd=_q2(remaining_3k_headroom),
        projected_loss_carryforward_next_year_usd=_q2(projected_cf_next),
        loss_harvest_needed_to_break_even_usd=_q2(loss_harvest_break_even),
        loss_harvest_target_for_max_3k_usd=_q2(loss_harvest_for_max_3k),
        tax_free_gain_budget_usd=_q2(tax_free_gain_budget),
        max_potential_tax_saving_usd=max_potential_saving,
        total_unrealized_gains_usd=_q2(total_unrealized_gains),
        total_unrealized_losses_usd=_q2(total_unrealized_losses),
        prohibited_unrealized_losses_usd=_q2(prohibited_unrealized_losses),
        prohibited_unrealized_gains_usd=_q2(prohibited_unrealized_gains),
        should_expand_in_email=should_expand_in_email,
        email_expand_reasons=expand_reasons,
        paired_tax_plan=paired_tax_plan,
        harvest_candidates=harvest_candidates,
        approaching_long_term_lots=approaching_lots,
        realized_sales=realized_sales,
        option_realized_records=option_records,
        fifo_position_drifts=fifo_drifts,
        symbol_summaries=symbol_summaries,
        actions=actions,
        data_warnings=data_warnings,
        has_incomplete_data=has_incomplete_data,
    )


def evaluate_tax_switch(
    *,
    sell_symbol: str,
    buy_symbol: str,
    expected_annual_alpha_pct: Decimal,
    constitution: InvestmentConstitution,
    snapshot: PortfolioSnapshot | None = None,
    transactions: list[Transaction] | None = None,
    quantity: Decimal | None = None,
    current_price: Decimal | None = None,
    avg_cost: Decimal | None = None,
    holding_term: HoldingTerm | None = None,
    horizon_years: int | None = None,
    baseline_old_return_pct: Decimal = Decimal("8.0"),
    as_of_date: date | None = None,
):
    """Evaluate whether switching out of a CA Taxable holding clears the tax-drag hurdle."""
    from investment_agent.tax.models import TaxSwitchAnalysis

    sell_sym = sell_symbol.strip().upper()
    buy_sym = buy_symbol.strip().upper()
    ref_date = as_of_date or (snapshot.as_of.date() if snapshot is not None else date.today())
    tax_cfg = constitution.tax_profile
    years = horizon_years or constitution.engine_calibration.tax_switch_horizon_years
    warnings: list[str] = []

    qty_val = quantity
    px_val = current_price
    cost_val = avg_cost
    term_val = holding_term

    # Optionally resolve taxable holding from snapshot
    if snapshot is not None and (qty_val is None or px_val is None or cost_val is None):
        acct_types = {a.account_id: a.account_type for a in snapshot.accounts}
        taxable_pos = [
            p
            for p in snapshot.positions
            if p.symbol.upper() == sell_sym
            and acct_types.get(p.account_id, p.account_type) == AccountType.TAXABLE
            and p.quantity > _ZERO
        ]
        if taxable_pos:
            tot_qty = sum((p.quantity for p in taxable_pos), _ZERO)
            tot_mv = sum((p.market_value for p in taxable_pos), _ZERO)
            cost_sum = Decimal("0")
            has_all_cost = True
            for p in taxable_pos:
                if p.cost_basis is not None and p.cost_basis > _ZERO:
                    cost_sum += p.cost_basis
                elif p.average_cost is not None and p.average_cost > _ZERO:
                    cost_sum += p.average_cost * p.quantity
                else:
                    has_all_cost = False
            if qty_val is None:
                qty_val = tot_qty
            if px_val is None and tot_qty > _ZERO:
                px_val = tot_mv / tot_qty
            if cost_val is None and has_all_cost and tot_qty > _ZERO:
                cost_val = cost_sum / tot_qty

    # Check approaching LT window via FIFO lots if transactions supplied
    if transactions and term_val is None:
        buy_dates = sorted(
            tx.tx_date
            for tx in transactions
            if tx.symbol
            and tx.symbol.upper() == sell_sym
            and tx.tx_type == TransactionType.BUY
            and tx.tx_date <= ref_date
        )
        if buy_dates:
            oldest = buy_dates[0]
            lt_date = _add_one_year(oldest)
            if ref_date >= lt_date:
                term_val = HoldingTerm.LONG_TERM
            else:
                term_val = HoldingTerm.SHORT_TERM
                days_rem = (lt_date - ref_date).days
                if days_rem <= tax_cfg.lt_approaching_window_days:
                    warnings.append(
                        f"临近长期优惠税率：最早买入批次距满 1 年仅剩 {days_rem} 天"
                        f"（{lt_date.isoformat()} 转 LT），"
                        f"等待可从 {tax_cfg.short_term_tax_rate_pct}% 降至 "
                        f"{tax_cfg.long_term_tax_rate_pct}%。"
                    )

    if qty_val is None or qty_val <= _ZERO:
        raise ValueError(f"无法确定 {sell_sym} 拟卖出数量，请通过 --qty 提供。")
    if px_val is None or px_val <= _ZERO:
        raise ValueError(f"无法确定 {sell_sym} 当前价格，请通过 --price 提供。")
    if cost_val is None or cost_val < _ZERO:
        raise ValueError(f"无法确定 {sell_sym} 持仓成本，请通过 --avg-cost 提供。")

    if term_val is None:
        term_val = HoldingTerm.LONG_TERM
        warnings.append("未提供买入日期或持仓期限，默认按 LONG_TERM (长期) 税率估算。")

    st_rate = tax_cfg.short_term_tax_rate_pct
    lt_rate = tax_cfg.long_term_tax_rate_pct
    applicable_rate = (
        st_rate if term_val == HoldingTerm.SHORT_TERM else lt_rate
    )
    t_now = float(applicable_rate) / 100.0
    t_lt = float(lt_rate) / 100.0

    proceeds = _q2(qty_val * px_val)
    basis = _q2(qty_val * cost_val)
    gain = _q2(proceeds - basis)

    v_f = float(proceeds)
    b_f = float(basis)
    r_old = float(baseline_old_return_pct) / 100.0
    r_new = (float(baseline_old_return_pct) + float(expected_annual_alpha_pct)) / 100.0

    if gain < _ZERO:
        # Loss harvesting bonus: selling unlocks immediate tax credit
        tax_credit = _q2((-gain) * applicable_rate / Decimal("100"))
        est_tax_bill = -tax_credit
        v_net = v_f + float(tax_credit)
        hold_term_val = v_f * ((1.0 + r_old) ** years) * (1.0 - t_lt) + t_lt * b_f
        switch_term_val = v_net * ((1.0 + r_new) ** years) * (1.0 - t_lt) + t_lt * v_net
        net_adv = _q2(Decimal(str(switch_term_val - hold_term_val)))
        warnings.append(
            f"注意 30 天洗售规则：卖出 {sell_sym} 后 31 天内勿在任何账户（含 IRA）买回同标的。"
        )
        verdict = "TLH_BONUS_SWITCH"
        rationale = (
            f"{sell_sym} 当前浮亏 ${_q2(-gain)}，换股可额外释放约 ${tax_credit} 抵税额度，"
            "无税负损耗门槛。"
        )
        return TaxSwitchAnalysis(
            sell_symbol=sell_sym,
            buy_symbol=buy_sym,
            holding_term=term_val,
            quantity_to_sell=qty_val,
            current_price=_q2(px_val),
            cost_basis_per_share=_q2(cost_val),
            gross_proceeds_usd=proceeds,
            cost_basis_usd=basis,
            unrealized_gain_loss_usd=gain,
            applicable_tax_rate_pct=applicable_rate,
            long_term_tax_rate_pct=lt_rate,
            horizon_years=years,
            baseline_old_return_pct=baseline_old_return_pct,
            expected_annual_alpha_pct=expected_annual_alpha_pct,
            estimated_tax_bill_usd=est_tax_bill,
            net_reinvestable_usd=_q2(Decimal(str(v_net))),
            tax_drag_pct=Decimal("0.00"),
            capital_recovery_annual_hurdle_pct=Decimal("0.00"),
            exact_after_tax_breakeven_alpha_pct=Decimal("0.00"),
            hold_terminal_after_tax_usd=_q2(Decimal(str(hold_term_val))),
            switch_terminal_after_tax_usd=_q2(Decimal(str(switch_term_val))),
            net_advantage_usd=net_adv,
            verdict=verdict,
            rationale=rationale,
            warnings=warnings,
        )

    # Unrealized gain (or breakeven)
    tax_now = float(gain) * t_now
    est_tax_bill = _q2(Decimal(str(tax_now)))
    v_net = max(0.01, v_f - tax_now)
    tax_drag = _q2(Decimal(str((tax_now / v_f) * 100.0))) if v_f > 0 else Decimal("0.00")

    w_hold = v_f * ((1.0 + r_old) ** years) * (1.0 - t_lt) + t_lt * b_f
    w_switch = v_net * ((1.0 + r_new) ** years) * (1.0 - t_lt) + t_lt * v_net

    cap_recovery = (((v_f / v_net) ** (1.0 / years)) - 1.0) * 100.0
    rhs = (w_hold - t_lt * v_net) / (v_net * (1.0 - t_lt)) if t_lt < 1.0 else 1.0
    if rhs > 0:
        r_new_be = (rhs ** (1.0 / years)) - 1.0
        exact_be_alpha = (r_new_be - r_old) * 100.0
    else:
        exact_be_alpha = 0.0

    be_alpha_dec = _q2(Decimal(str(exact_be_alpha)))
    net_adv = _q2(Decimal(str(w_switch - w_hold)))
    verdict = (
        "SWITCH_WORTHWHILE"
        if expected_annual_alpha_pct >= be_alpha_dec
        else "HOLD_TAX_DRAG_TOO_HIGH"
    )
    if verdict == "SWITCH_WORTHWHILE":
        rationale = (
            f"预期年化超额 +{expected_annual_alpha_pct}% ≥ 税后打平门槛 +{be_alpha_dec}%"
            f"（{years} 年期），税后终值净多 ${_q2(Decimal(str(w_switch - w_hold)))}。"
        )
    else:
        rationale = (
            f"税后不划算，拦截换手：卖出需交税 ${est_tax_bill}（损耗本金 {tax_drag}%），"
            f"{years} 年期需 {buy_sym} 每年跑赢至少 +{be_alpha_dec}% 才回本"
            f"（当前预期仅 +{expected_annual_alpha_pct}%）。"
        )

    return TaxSwitchAnalysis(
        sell_symbol=sell_sym,
        buy_symbol=buy_sym,
        holding_term=term_val,
        quantity_to_sell=qty_val,
        current_price=_q2(px_val),
        cost_basis_per_share=_q2(cost_val),
        gross_proceeds_usd=proceeds,
        cost_basis_usd=basis,
        unrealized_gain_loss_usd=gain,
        applicable_tax_rate_pct=applicable_rate,
        long_term_tax_rate_pct=lt_rate,
        horizon_years=years,
        baseline_old_return_pct=baseline_old_return_pct,
        expected_annual_alpha_pct=expected_annual_alpha_pct,
        estimated_tax_bill_usd=est_tax_bill,
        net_reinvestable_usd=_q2(Decimal(str(v_net))),
        tax_drag_pct=tax_drag,
        capital_recovery_annual_hurdle_pct=_q2(Decimal(str(cap_recovery))),
        exact_after_tax_breakeven_alpha_pct=be_alpha_dec,
        hold_terminal_after_tax_usd=_q2(Decimal(str(w_hold))),
        switch_terminal_after_tax_usd=_q2(Decimal(str(w_switch))),
        net_advantage_usd=net_adv,
        verdict=verdict,
        rationale=rationale,
        warnings=warnings,
    )

