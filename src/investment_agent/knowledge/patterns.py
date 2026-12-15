"""Deterministic pattern detector and knowledge status summary (PRD v1.5 PR-4)."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date

from investment_agent.config.constitution import InvestmentConstitution
from investment_agent.decisions.journal import DecisionState
from investment_agent.knowledge.models import (
    KnowledgeStatusSummary,
    OverrideStatus,
    PatternReport,
    ReviewTrigger,
    RulePatternStat,
    SignalVerdict,
)
from investment_agent.knowledge.store import KnowledgeStore


def _count_pending_outcomes(
    store: KnowledgeStore,
    constitution: InvestmentConstitution,
    ref_date: date,
) -> int:
    horizons = sorted(set(constitution.engine_calibration.outcome_horizons_days))
    existing_ids = {o.outcome_id for o in store.load_outcomes()}
    count = 0
    for rec in store.load_recommendations():
        age = (ref_date - rec.as_of_date).days
        for h in horizons:
            if age >= h and f"{rec.rec_id}:{h}d" not in existing_ids:
                count += 1
    return count


def detect_patterns(
    store: KnowledgeStore,
    constitution: InvestmentConstitution,
    *,
    as_of_date: date | None = None,
) -> PatternReport:
    """Detect repeated rejections, rule outcome bias, stale dossiers/lessons, and weekly topics."""
    ref_date = as_of_date or date.today()
    cal = constitution.engine_calibration

    logs = store.load_decision_logs()
    outcomes = store.load_outcomes()
    overrides = store.load_overrides()
    dossiers = store.load_dossiers()
    lessons = store.load_lessons()
    industries = store.load_industries()

    # 1. Repeated rejections
    rej_counts: Counter[tuple[str, str]] = Counter()
    for log in logs:
        if log.decision_state == DecisionState.REJECTED_WITH_REASON:
            r_code = log.rule_code or log.recommended_action or "GENERAL"
            rej_counts[(log.symbol.upper(), r_code)] += 1
    repeated_rejections = [
        RulePatternStat(rule_code=r_code, symbol=sym, rejection_count=cnt)
        for (sym, r_code), cnt in sorted(rej_counts.items())
        if cnt >= cal.repeated_rejection_threshold
    ]

    # 2. Rule outcome statistics
    outcome_buckets: dict[str, dict[SignalVerdict, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    for out in outcomes:
        key = out.rule_code or out.action
        outcome_buckets[key][out.signal_verdict] += 1
    rule_stats = [
        RulePatternStat(
            rule_code=r_code,
            validated_count=counts[SignalVerdict.VALIDATED],
            falsified_count=counts[SignalVerdict.FALSIFIED],
            missed_upside_count=counts[SignalVerdict.MISSED_UPSIDE],
            inconclusive_count=counts[SignalVerdict.INCONCLUSIVE],
        )
        for r_code, counts in sorted(outcome_buckets.items())
    ]

    # 3. Stale dossiers & lessons
    stale_dossiers = [
        sym
        for sym, d in sorted(dossiers.items())
        if d.next_review_after is not None and ref_date > d.next_review_after
    ]
    stale_lessons = [
        card.id
        for card in lessons
        if card.status in {"active", "draft"}
        and card.review_after is not None
        and ref_date > card.review_after
    ]

    # 4. Expiring or expired overrides
    woken_or_expiring: list[str] = []
    for ov in overrides:
        if ov.status != OverrideStatus.ACTIVE:
            continue
        days_rem = (ov.expires_at - ref_date).days
        if days_rem < 0:
            woken_or_expiring.append(
                f"{ov.symbol} {ov.override_id if hasattr(ov, 'override_id') else ov.id}: "
                f"已于 {ov.expires_at.isoformat()} 到期"
            )
        elif days_rem <= 7:
            woken_or_expiring.append(
                f"{ov.symbol} {ov.id}: 将于 {ov.expires_at.isoformat()} 到期（剩余 {days_rem} 天）"
            )

    pending_cnt = _count_pending_outcomes(store, constitution, ref_date)

    # 5. Weekly Co-Creation Topic Triggers (PRD v1.5 §4)
    topics: list[str] = []
    for stat in repeated_rejections:
        topics.append(
            f"[触发源1 · 决策摩擦] 拆解 {stat.symbol} 规则 `{stat.rule_code}` "
            f"连续 {stat.rejection_count} 次被驳回的反例与配置边界"
        )
    for stat in rule_stats:
        if stat.falsified_count + stat.missed_upside_count >= 2:
            topics.append(
                f"[触发源1 · 归因偏差] 复核 `{stat.rule_code}` "
                f"(falsified={stat.falsified_count}, missed_upside={stat.missed_upside_count})"
            )
    active_industries = [ind for ind in industries if ind.status == "active"]
    if active_industries:
        names = "、".join(ind.name for ind in active_industries[:3])
        topics.append(
            f"[触发源2 · 行业学习阶梯] 围绕活跃赛道（{names}）推进 1 项核心模块深潜"
        )
    if not topics:
        topics.append(
            "[触发源3 · 隐含风险与行为盲区] 核查 ETF 穿透重叠暴露、税务批次或高估值区间纪律"
        )

    return PatternReport(
        as_of_date=ref_date,
        pending_outcomes_count=pending_cnt,
        stale_dossiers=stale_dossiers,
        stale_lessons=stale_lessons,
        repeated_rejections=repeated_rejections,
        rule_outcome_stats=rule_stats,
        woken_or_expiring_overrides=woken_or_expiring,
        suggested_weekly_topics=topics,
    )


def get_knowledge_status(
    store: KnowledgeStore,
    constitution: InvestmentConstitution,
    *,
    as_of_date: date | None = None,
) -> KnowledgeStatusSummary:
    """Summarize Compound Knowledge directory health for `invest-agent knowledge-status`."""
    ref_date = as_of_date or date.today()
    overrides = store.load_overrides()
    active_cnt = 0
    expiring_cnt = 0
    triggers: list[ReviewTrigger] = []

    for ov in overrides:
        if ov.status != OverrideStatus.ACTIVE:
            continue
        days_rem = (ov.expires_at - ref_date).days
        if days_rem < 0:
            expiring_cnt += 1
            triggers.append(
                ReviewTrigger(
                    trigger_type="override_expired",
                    severity="warning",
                    symbol=ov.symbol,
                    message=f"{ov.symbol} 例外 {ov.id} 已过期（{ov.expires_at.isoformat()}）。",
                )
            )
        else:
            active_cnt += 1
            if days_rem <= 7:
                expiring_cnt += 1
                triggers.append(
                    ReviewTrigger(
                        trigger_type="override_expiring_soon",
                        severity="info",
                        symbol=ov.symbol,
                        message=f"{ov.symbol} 例外 {ov.id} 将在 {days_rem} 天内到期。",
                    )
                )

    pattern_rep = detect_patterns(store, constitution, as_of_date=ref_date)
    for stat in pattern_rep.repeated_rejections:
        triggers.append(
            ReviewTrigger(
                trigger_type="repeated_rejection",
                severity="info",
                symbol=stat.symbol,
                message=(
                    f"{stat.symbol} ({stat.rule_code}) 已累计被驳回 {stat.rejection_count} 次。"
                ),
            )
        )
    if pattern_rep.pending_outcomes_count > 0:
        triggers.append(
            ReviewTrigger(
                trigger_type="pending_outcomes",
                severity="info",
                message=(
                    f"有 {pattern_rep.pending_outcomes_count} 条历史建议"
                    "已满 30/90/180 天待归因。"
                ),
            )
        )

    return KnowledgeStatusSummary(
        as_of_date=ref_date,
        active_overrides_count=active_cnt,
        expiring_or_woken_overrides_count=expiring_cnt,
        recommendations_count=len(store.load_recommendations()),
        outcomes_count=len(store.load_outcomes()),
        pending_outcomes_count=pattern_rep.pending_outcomes_count,
        decision_logs_count=len(store.load_decision_logs()),
        dossiers_count=len(store.load_dossiers()),
        lessons_count=len(store.load_lessons()),
        industries_count=len(store.load_industries()),
        review_triggers=triggers,
    )


def format_patterns_markdown(report: PatternReport) -> str:
    """Render PatternReport as readable Chinese Markdown for Retrospective Skill."""
    lines = [
        f"## 投研模式与复盘信号诊断 ({report.as_of_date})",
        f"- **待回填到期建议**：{report.pending_outcomes_count} 条",
        f"- **到期/待复核档案**：{', '.join(report.stale_dossiers) or '无'}",
        f"- **到期/待复核教训**：{', '.join(report.stale_lessons) or '无'}",
        f"- **到期/临期例外**：{len(report.woken_or_expiring_overrides)} 条",
        "",
    ]
    if report.repeated_rejections:
        lines.append("### 高频驳回规则")
        for s in report.repeated_rejections:
            lines.append(f"- **{s.symbol}** `{s.rule_code}`：被驳回 {s.rejection_count} 次")
        lines.append("")
    if report.rule_outcome_stats:
        lines.extend(
            [
                "### 规则量化归因统计",
                "| 规则码 | validated | falsified | missed_upside | inconclusive |",
                "| :--- | ---: | ---: | ---: | ---: |",
            ]
        )
        for s in report.rule_outcome_stats:
            lines.append(
                f"| {s.rule_code} | {s.validated_count} | {s.falsified_count} | "
                f"{s.missed_upside_count} | {s.inconclusive_count} |"
            )
        lines.append("")
    lines.append("### 周度共创推荐选题（按优先级）")
    for idx, topic in enumerate(report.suggested_weekly_topics, start=1):
        lines.append(f"{idx}. {topic}")
    return "\n".join(lines)


def format_knowledge_status_markdown(summary: KnowledgeStatusSummary) -> str:
    """Render KnowledgeStatusSummary as concise Markdown."""
    lines = [
        f"## Knowledge Base 健康度 ({summary.as_of_date})",
        (
            f"- 活跃例外：`{summary.active_overrides_count}`"
            f"（临期/过期 `{summary.expiring_or_woken_overrides_count}`）"
        ),
        (
            f"- 建议账本：`{summary.recommendations_count}` 条 | "
            f"归因结果：`{summary.outcomes_count}` 条"
            f"（待回填 `{summary.pending_outcomes_count}`）"
        ),
        f"- 决策日志：`{summary.decision_logs_count}` 条",
        (
            f"- 标的研究档案：`{summary.dossiers_count}` 份 | "
            f"蒸馏教训：`{summary.lessons_count}` 条 | "
            f"活跃赛道档案：`{summary.industries_count}` 份"
        ),
    ]
    if summary.review_triggers:
        lines.append("")
        lines.append("### 待关注触发信号")
        for t in summary.review_triggers:
            lines.append(f"- [{t.severity.upper()}] {t.message}")
    return "\n".join(lines)
