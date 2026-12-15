"""Read-only knowledge context aggregator for PDI & daily briefings (PRD v1.5 PR-3)."""

from __future__ import annotations

from collections import Counter
from datetime import date

from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.decisions.journal import DecisionLog, DecisionState
from investment_agent.knowledge.models import (
    KnowledgeContext,
    LessonCard,
    OverrideEvaluation,
    OverrideStatus,
    ReviewTrigger,
)
from investment_agent.knowledge.overrides import evaluate_override_for_recommendation
from investment_agent.knowledge.store import KnowledgeStore
from investment_agent.pdi.models import PDIRunResult


def build_knowledge_context(
    store: KnowledgeStore,
    pdi_result: PDIRunResult,
    constitution: InvestmentConstitution,
    *,
    as_of_date: date | None = None,
    decision_logs: list[DecisionLog] | None = None,
) -> KnowledgeContext:
    """Aggregate override evaluations, review triggers, dossiers, and matched lessons."""
    ref_date = as_of_date or pdi_result.as_of.date()
    cal = constitution.engine_calibration
    rec_by_sym = {r.symbol.upper(): r for r in pdi_result.recommendations}

    overrides = store.load_overrides()
    active_overrides: list[OverrideEvaluation] = []
    woken_overrides: list[OverrideEvaluation] = []
    triggers: list[ReviewTrigger] = []

    for ov in overrides:
        if ov.status != OverrideStatus.ACTIVE:
            continue
        rec = rec_by_sym.get(ov.symbol.upper())
        if rec is not None:
            ev = evaluate_override_for_recommendation(
                ov,
                rec,
                as_of_date=ref_date,
                max_ttl_days=cal.max_override_ttl_days,
            )
        elif ref_date > ov.expires_at:
            ev = OverrideEvaluation(
                override_id=ov.id,
                symbol=ov.symbol,
                reason=ov.reason,
                rule_code=ov.rule_code,
                expires_at=ov.expires_at,
                effective_status=OverrideStatus.EXPIRED,
                is_suppressed=False,
                days_remaining=(ov.expires_at - ref_date).days,
                invalidation_reason=f"Override {ov.id} expired on {ov.expires_at.isoformat()}.",
                note=f"OVERRIDE EXPIRED: {ov.id} expired on {ov.expires_at.isoformat()}.",
            )
        else:
            days_rem = (ov.expires_at - ref_date).days
            ev = OverrideEvaluation(
                override_id=ov.id,
                symbol=ov.symbol,
                reason=ov.reason,
                rule_code=ov.rule_code,
                expires_at=ov.expires_at,
                effective_status=OverrideStatus.ACTIVE,
                is_suppressed=False,
                days_remaining=days_rem,
                expiring_soon=days_rem <= 7,
            )

        if ev.effective_status in {OverrideStatus.EXPIRED, OverrideStatus.INVALIDATED}:
            woken_overrides.append(ev)
            triggers.append(
                ReviewTrigger(
                    trigger_type="override_wakeup",
                    severity="warning",
                    symbol=ev.symbol,
                    message=(
                        f"{ev.symbol} 例外 {ev.override_id} 已"
                        f"{'到期' if ev.effective_status == OverrideStatus.EXPIRED else '破位失效'}"
                        f"（{ev.invalidation_reason}），已恢复自动提醒。"
                    ),
                )
            )
        elif ev.is_suppressed:
            active_overrides.append(ev)
            if ev.expiring_soon:
                triggers.append(
                    ReviewTrigger(
                        trigger_type="override_expiring_soon",
                        severity="info",
                        symbol=ev.symbol,
                        message=(
                            f"{ev.symbol} 例外 {ev.override_id} 将于 {ev.expires_at.isoformat()} "
                            f"到期（剩余 {ev.days_remaining} 天），请在周末共创时复核。"
                        ),
                    )
                )

    # Detect repeated rejections from decision ledger
    logs = decision_logs if decision_logs is not None else store.load_decision_logs()
    rej_counts: Counter[tuple[str, str]] = Counter()
    for log in logs:
        if log.decision_state == DecisionState.REJECTED_WITH_REASON:
            rule_key = log.rule_code or log.recommended_action or "GENERAL"
            rej_counts[(log.symbol.upper(), rule_key)] += 1
    for (sym, rule_key), cnt in sorted(rej_counts.items()):
        if cnt >= cal.repeated_rejection_threshold:
            triggers.append(
                ReviewTrigger(
                    trigger_type="repeated_rejection",
                    severity="info",
                    symbol=sym,
                    message=(
                        f"{sym} ({rule_key}) 已连续被驳回 {cnt} 次"
                        f"（阈值 {cal.repeated_rejection_threshold}），建议在周度复盘时排查。"
                    ),
                )
            )

    dossiers = store.load_dossiers()
    lessons = store.load_lessons()
    active_lessons = [
        card
        for card in lessons
        if card.status == "active" and card.confidence in {"medium", "high"}
    ]

    matched_lessons: dict[str, list[LessonCard]] = {}
    for sym, rec in rec_by_sym.items():
        dossier = dossiers.get(sym)
        sym_tags = set(dossier.tags) if dossier else set()
        matches: list[LessonCard] = []
        for card in active_lessons:
            rule_hit = bool(rec.rule_code and rec.rule_code in card.applies_to_rules)
            tag_hit = bool(sym_tags and (sym_tags & set(card.applies_to_tags)))
            if rule_hit or tag_hit:
                matches.append(card)
            if len(matches) >= 2:
                break
        if matches:
            matched_lessons[sym] = matches

    return KnowledgeContext(
        active_overrides=active_overrides,
        woken_overrides=woken_overrides,
        review_triggers=triggers,
        dossier_summaries=dossiers,
        matched_lessons=matched_lessons,
    )
