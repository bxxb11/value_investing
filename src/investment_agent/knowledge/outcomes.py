"""Deterministic 30/90/180-day outcome attribution engine (PRD v1.5 PR-4)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.data_sources.market_data import MarketDataProvider, YFinanceMarketDataProvider
from investment_agent.knowledge.models import OutcomeRecord, SignalVerdict
from investment_agent.knowledge.store import KnowledgeStore


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def classify_signal_verdict(
    action: str,
    *,
    abs_return_pct: Decimal,
    excess_return_pct: Decimal,
) -> SignalVerdict:
    """Apply deterministic outcome verdict rules from Compound Knowledge v1.0 §4.3."""
    if action in {"Strong Buy", "Accumulate"}:
        if abs_return_pct > Decimal("0") and excess_return_pct >= Decimal("0"):
            return SignalVerdict.VALIDATED
        if abs_return_pct < Decimal("-10") or excess_return_pct < Decimal("-8"):
            return SignalVerdict.FALSIFIED
        return SignalVerdict.INCONCLUSIVE

    if action in {"Trim", "Exit / Review"}:
        if abs_return_pct <= Decimal("-5") or excess_return_pct <= Decimal("-5"):
            return SignalVerdict.VALIDATED
        if abs_return_pct > Decimal("0") and excess_return_pct >= Decimal("5"):
            return SignalVerdict.MISSED_UPSIDE
        return SignalVerdict.INCONCLUSIVE

    return SignalVerdict.INCONCLUSIVE


def evaluate_outcomes(
    store: KnowledgeStore,
    constitution: InvestmentConstitution,
    *,
    market_provider: MarketDataProvider | None = None,
    as_of_date: date | None = None,
    offline: bool = False,
) -> list[OutcomeRecord]:
    """Backfill mature 30/90/180-day recommendations into ``knowledge/ledger/outcomes.jsonl``."""
    ref_date = as_of_date or date.today()
    horizons = sorted(set(constitution.engine_calibration.outcome_horizons_days))
    recs = store.load_recommendations()
    if not recs:
        return []

    existing_ids = {item.outcome_id for item in store.load_outcomes()}
    pending: list[tuple[int, int]] = []
    symbols_needed: set[str] = set()

    for idx, rec in enumerate(recs):
        age_days = (ref_date - rec.as_of_date).days
        for h in horizons:
            if age_days < h:
                continue
            outcome_id = f"{rec.rec_id}:{h}d"
            if outcome_id in existing_ids:
                continue
            pending.append((idx, h))
            symbols_needed.add(rec.symbol.upper())
            symbols_needed.add(rec.benchmark_symbol.upper())

    if not pending:
        return []

    if market_provider is None and offline:
        return []

    provider = market_provider or YFinanceMarketDataProvider()
    fetched = provider.fetch_latest_prices(sorted(symbols_needed))
    price_by_sym = {mp.symbol.upper(): mp.close_price for mp in fetched}

    logs = store.load_decision_logs()
    decision_by_rec_id = {log.rec_id: log.decision_state.value for log in logs if log.rec_id}
    decision_by_sym = {log.symbol.upper(): log.decision_state.value for log in logs}

    created: list[OutcomeRecord] = []
    for idx, horizon in pending:
        rec = recs[idx]
        sym = rec.symbol.upper()
        bench = rec.benchmark_symbol.upper()
        eval_price = price_by_sym.get(sym)
        if eval_price is None or rec.price_at_rec <= Decimal("0"):
            continue
        abs_ret = _q2(((eval_price - rec.price_at_rec) / rec.price_at_rec) * Decimal("100"))

        bench_eval = price_by_sym.get(bench)
        if (
            bench_eval is not None
            and rec.benchmark_price_at_rec is not None
            and rec.benchmark_price_at_rec > Decimal("0")
        ):
            bench_ret = _q2(
                ((bench_eval - rec.benchmark_price_at_rec) / rec.benchmark_price_at_rec)
                * Decimal("100")
            )
        else:
            bench_ret = Decimal("0.00")

        excess_ret = _q2(abs_ret - bench_ret)
        verdict = classify_signal_verdict(
            rec.action,
            abs_return_pct=abs_ret,
            excess_return_pct=excess_ret,
        )
        user_state = decision_by_rec_id.get(rec.rec_id) or decision_by_sym.get(sym, "")
        created.append(
            OutcomeRecord(
                outcome_id=f"{rec.rec_id}:{horizon}d",
                rec_id=rec.rec_id,
                symbol=sym,
                action=rec.action,
                rule_code=rec.rule_code,
                horizon_days=horizon,
                evaluated_at=ref_date,
                price_at_rec=rec.price_at_rec,
                price_at_eval=eval_price,
                abs_return_pct=abs_ret,
                benchmark_symbol=bench,
                benchmark_return_pct=bench_ret,
                excess_return_pct=excess_ret,
                signal_verdict=verdict,
                user_decision_state=user_state,
            )
        )

    if created:
        store.append_outcomes(created)
    return created


def format_outcomes_markdown(
    records: list[OutcomeRecord],
    *,
    total_count: int | None = None,
) -> str:
    """Render newly evaluated outcome attribution records as Markdown."""
    if not records:
        suffix = f"（历史累计 {total_count} 条）" if total_count is not None else ""
        return f"暂无新增到期（30/90/180 天）待归因建议{suffix}。"

    lines = [
        f"## 建议结果量化归因报告（新增 {len(records)} 条）",
        (
            "| Outcome ID | 标的 | 建议动作 | 规则码 | 窗口 | "
            "建议价 → 评估价 | 绝对收益 | 超额收益 | 判定 | 用户决策 |"
        ),
        "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- | :--- |",
    ]
    for r in records:
        lines.append(
            f"| {r.outcome_id} | {r.symbol} | {r.action} | {r.rule_code or '-'} | "
            f"{r.horizon_days}d | ${r.price_at_rec} → ${r.price_at_eval} | "
            f"{r.abs_return_pct}% | {r.excess_return_pct}% | {r.signal_verdict.value} | "
            f"{r.user_decision_state or '-'} |"
        )
    return "\n".join(lines)
