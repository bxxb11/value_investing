"""Tests for PRD v1.5 PR-4 (outcome attribution, patterns, skills) & PR-5 (30d observation)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml

from investment_agent.briefing.generator import generate_daily_briefing
from investment_agent.cli import _cmd_review_outcomes
from investment_agent.cli import main as cli_main
from investment_agent.config.constitution import load_constitution
from investment_agent.data_sources.market_data import StaticMarketDataProvider
from investment_agent.decisions.challenge import generate_pre_trade_challenge
from investment_agent.decisions.journal import DecisionLog, DecisionState
from investment_agent.knowledge import (
    KnowledgeStore,
    RecommendationLedgerEntry,
    SignalVerdict,
    build_knowledge_context,
    classify_signal_verdict,
    detect_patterns,
    evaluate_outcomes,
    get_knowledge_status,
)
from investment_agent.models.domain import (
    Account,
    AccountType,
    AssetType,
    Broker,
    CashBalance,
    MarketPrice,
    Position,
)
from investment_agent.pdi.engine import evaluate_portfolio_decisions
from investment_agent.pdi.models import (
    FundamentalsStatus,
    ThesisRecord,
    ValuationAnchor,
)
from investment_agent.portfolio.snapshot import build_portfolio_snapshot
from investment_agent.quality import find_stale_broker_snapshots


def _build_snapshot(
    *,
    as_of_date: date = date(2026, 12, 1),
    broker_basis_date: date | None = None,
    nvda_price: Decimal = Decimal("100"),
    voo_price: Decimal = Decimal("500"),
):
    as_of = datetime(as_of_date.year, as_of_date.month, as_of_date.day, 16, 0, tzinfo=UTC)
    basis_day = broker_basis_date or as_of_date
    pos_as_of = datetime(basis_day.year, basis_day.month, basis_day.day, 16, 0, tzinfo=UTC)
    acct = Account(
        account_id="robinhood_RH-1",
        broker=Broker.ROBINHOOD,
        account_type=AccountType.TAXABLE,
    )
    pos = [
        Position(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            symbol="VOO",
            asset_type=AssetType.ETF,
            quantity=Decimal("140"),
            average_cost=Decimal("450"),
            market_price=voo_price,
            market_value=Decimal("140") * voo_price,
            as_of=pos_as_of,
            source="test",
        ),
        Position(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            symbol="NVDA",
            asset_type=AssetType.EQUITY,
            quantity=Decimal("180"),
            average_cost=Decimal("80"),
            market_price=nvda_price,
            market_value=Decimal("180") * nvda_price,
            as_of=pos_as_of,
            source="test",
        ),
    ]
    cash = [
        CashBalance(
            account_id="robinhood_RH-1",
            broker=Broker.ROBINHOOD,
            amount=Decimal("12000"),
            as_of=pos_as_of,
            source="test",
        )
    ]
    prices = [
        MarketPrice(symbol="VOO", close_price=voo_price, price_date=as_of_date, source="test"),
        MarketPrice(symbol="NVDA", close_price=nvda_price, price_date=as_of_date, source="test"),
    ]
    return build_portfolio_snapshot(
        accounts=[acct],
        positions=pos,
        cash_balances=cash,
        market_prices=prices,
        as_of=as_of,
    )


def test_classify_and_evaluate_outcomes_with_dedup(tmp_path: Path) -> None:
    assert (
        classify_signal_verdict(
            "Strong Buy",
            abs_return_pct=Decimal("15.0"),
            excess_return_pct=Decimal("5.0"),
        )
        == SignalVerdict.VALIDATED
    )
    assert (
        classify_signal_verdict(
            "Strong Buy",
            abs_return_pct=Decimal("-12.0"),
            excess_return_pct=Decimal("-9.0"),
        )
        == SignalVerdict.FALSIFIED
    )
    assert (
        classify_signal_verdict(
            "Trim",
            abs_return_pct=Decimal("12.0"),
            excess_return_pct=Decimal("7.0"),
        )
        == SignalVerdict.MISSED_UPSIDE
    )

    constitution = load_constitution("config/investment_constitution.yaml")
    store = KnowledgeStore(tmp_path / "knowledge")
    store.append_recommendations(
        [
            RecommendationLedgerEntry(
                rec_id="2026-08-01:NVDA:STRONG_BUY",
                as_of_date=date(2026, 8, 1),
                symbol="NVDA",
                action="Strong Buy",
                resolution_priority="P3",
                rule_code="P3_DEEP_DISCOUNT",
                price_at_rec=Decimal("100"),
                benchmark_symbol="VOO",
                benchmark_price_at_rec=Decimal("500"),
            ),
            RecommendationLedgerEntry(
                rec_id="2026-08-01:TSM:TRIM",
                as_of_date=date(2026, 8, 1),
                symbol="TSM",
                action="Trim",
                resolution_priority="P3",
                rule_code="P3_OVERVALUED",
                price_at_rec=Decimal("100"),
                benchmark_symbol="VOO",
                benchmark_price_at_rec=Decimal("500"),
            ),
        ]
    )

    provider = StaticMarketDataProvider(
        prices=[
            MarketPrice(
                symbol="NVDA",
                close_price=Decimal("120"),
                price_date=date(2026, 12, 1),
                source="static",
            ),
            MarketPrice(
                symbol="TSM",
                close_price=Decimal("115"),
                price_date=date(2026, 12, 1),
                source="static",
            ),
            MarketPrice(
                symbol="VOO",
                close_price=Decimal("525"),
                price_date=date(2026, 12, 1),
                source="static",
            ),
        ]
    )

    # 122 days elapsed since 2026-08-01 -> 30d and 90d horizons mature (2 * 2 = 4 outcomes)
    created = evaluate_outcomes(
        store,
        constitution,
        market_provider=provider,
        as_of_date=date(2026, 12, 1),
    )
    assert len(created) == 4
    by_sym = {rec.symbol: rec.signal_verdict for rec in created}
    assert by_sym["NVDA"] == SignalVerdict.VALIDATED
    assert by_sym["TSM"] == SignalVerdict.MISSED_UPSIDE

    # Re-running on same date deduplicates cleanly (0 new outcomes created)
    created_again = evaluate_outcomes(
        store,
        constitution,
        market_provider=provider,
        as_of_date=date(2026, 12, 1),
    )
    assert created_again == []

    # Direct helper _cmd_review_outcomes prints valid JSON
    buf = StringIO()
    with patch("sys.stdout", buf):
        rc = _cmd_review_outcomes(
            knowledge_dir=tmp_path / "knowledge",
            config_path=Path("config/investment_constitution.yaml"),
            as_of_date=date(2026, 12, 1),
            offline=False,
            output_format="json",
            market_provider=provider,
        )
    assert rc == 0
    assert json.loads(buf.getvalue()) == []


def test_detect_patterns_knowledge_status_and_cli(tmp_path: Path) -> None:
    kdir = tmp_path / "knowledge"
    store = KnowledgeStore(kdir)
    constitution = load_constitution("config/investment_constitution.yaml")

    for i in range(2):
        store.append_decision_log(
            DecisionLog(
                symbol="NVDA",
                decision_state=DecisionState.REJECTED_WITH_REASON,
                recommended_action="Trim",
                rule_code="P1_SINGLE_STOCK_CAP",
                rejection_reason=f"Keep core AI exposure #{i}",
            )
        )

    (kdir / "dossiers").mkdir(parents=True, exist_ok=True)
    (kdir / "dossiers" / "NVDA.md").write_text(
        "---\n"
        "symbol: NVDA\n"
        "status: healthy\n"
        "last_reviewed: 2026-06-01\n"
        "next_review_after: 2026-10-01\n"
        "tags: [ai_infra, capex]\n"
        "---\n"
        "# NVDA\n\n"
        "## 1. 一句话核心论点（供日报与快速 Recall）\n"
        "CUDA + NVLink 全栈护城河驱动数据中心自由现金流。\n",
        encoding="utf-8",
    )

    (kdir / "lessons").mkdir(parents=True, exist_ok=True)
    (kdir / "lessons" / "lsn_001.md").write_text(
        "---\n"
        'id: "LSN-001"\n'
        'title: "算力基建周期避免单看静态 P/E 过早减仓"\n'
        "status: active\n"
        "confidence: medium\n"
        "applies_to_tags: [ai_infra]\n"
        "applies_to_rules: [P1_SINGLE_STOCK_CAP]\n"
        "review_after: 2026-11-01\n"
        "---\n"
        "## 核心观察\n"
        "高 ROIC 平台期仅因单一指标超限减仓易错失复利。\n",
        encoding="utf-8",
    )

    (kdir / "industries").mkdir(parents=True, exist_ok=True)
    (kdir / "industries" / "semiconductor_equip.md").write_text(
        "---\n"
        "slug: semiconductor_equip\n"
        "name: 半导体设备与光刻供应链\n"
        "status: active\n"
        "started_at: 2026-10-01\n"
        "next_review_after: 2027-04-01\n"
        "etf_proxies: [SMH]\n"
        "candidate_leaders: [ASML, KLAC, NVDA]\n"
        "---\n"
        "# 半导体设备\n",
        encoding="utf-8",
    )

    report = detect_patterns(store, constitution, as_of_date=date(2026, 12, 1))
    assert len(report.repeated_rejections) == 1
    assert report.repeated_rejections[0].symbol == "NVDA"
    assert report.repeated_rejections[0].rejection_count == 2
    assert report.stale_dossiers == ["NVDA"]
    assert report.stale_lessons == ["LSN-001"]
    assert any("触发源1 · 决策摩擦" in topic for topic in report.suggested_weekly_topics)
    assert any("半导体设备与光刻供应链" in topic for topic in report.suggested_weekly_topics)

    status = get_knowledge_status(store, constitution, as_of_date=date(2026, 12, 1))
    assert status.dossiers_count == 1
    assert status.lessons_count == 1
    assert status.industries_count == 1
    assert any(t.trigger_type == "repeated_rejection" for t in status.review_triggers)

    out_status = StringIO()
    with patch("sys.stdout", out_status):
        rc1 = cli_main(
            [
                "knowledge-status",
                "--knowledge-dir",
                str(kdir),
                "--as-of",
                "2026-12-01",
                "--format",
                "json",
            ]
        )
    assert rc1 == 0
    assert json.loads(out_status.getvalue())["industries_count"] == 1

    out_patterns = StringIO()
    with patch("sys.stdout", out_patterns):
        rc2 = cli_main(
            [
                "detect-patterns",
                "--knowledge-dir",
                str(kdir),
                "--as-of",
                "2026-12-01",
                "--format",
                "json",
            ]
        )
    assert rc2 == 0
    assert json.loads(out_patterns.getvalue())["stale_dossiers"] == ["NVDA"]


def test_recall_analyze_compound_trial_and_feynman_check(tmp_path: Path) -> None:
    """Dry-run the Recall -> Analyze -> Compound loop with dossier, lesson, and industry."""
    kdir = tmp_path / "knowledge"
    (kdir / "dossiers").mkdir(parents=True, exist_ok=True)
    (kdir / "lessons").mkdir(parents=True, exist_ok=True)
    (kdir / "industries").mkdir(parents=True, exist_ok=True)

    (kdir / "dossiers" / "NVDA.md").write_text(
        "---\n"
        "symbol: NVDA\n"
        "status: healthy\n"
        "last_reviewed: 2026-11-20\n"
        "next_review_after: 2027-03-20\n"
        "tags: [ai_infra]\n"
        "---\n"
        "# NVDA\n\n"
        "## 1. 一句话核心论点（供日报与快速 Recall）\n"
        "数据中心算力软件栈形成双边网络效应。\n",
        encoding="utf-8",
    )
    (kdir / "lessons" / "lsn_moat.md").write_text(
        "---\n"
        'id: "LSN-MOAT"\n'
        'title: "确认护城河与现金流转化后再加仓"\n'
        "status: active\n"
        "confidence: high\n"
        "applies_to_tags: [ai_infra]\n"
        "applies_to_rules: [P3_DEEP_DISCOUNT]\n"
        "review_after: 2027-06-01\n"
        "---\n"
        "## 核心观察\n"
        "避免在 FCF 转化恶化时仅凭估值便宜买入。\n",
        encoding="utf-8",
    )
    (kdir / "industries" / "cloud_infra.md").write_text(
        "---\n"
        "slug: cloud_infra\n"
        "name: AI 云基础设施\n"
        "status: active\n"
        "started_at: 2026-11-01\n"
        "next_review_after: 2027-05-01\n"
        "etf_proxies: [QQQM]\n"
        "candidate_leaders: [NVDA, MSFT]\n"
        "---\n",
        encoding="utf-8",
    )

    constitution = load_constitution("config/investment_constitution.yaml")
    snapshot = _build_snapshot(as_of_date=date(2026, 12, 1), nvda_price=Decimal("100"))
    theses = {
        "NVDA": ThesisRecord(
            symbol="NVDA",
            thesis_summary="AI compute moat",
            fundamentals_status=FundamentalsStatus.HEALTHY,
            last_reviewed=date(2026, 11, 20),
        )
    }
    valuations = {
        "NVDA": ValuationAnchor(
            symbol="NVDA",
            bear_value=Decimal("85"),
            base_value=Decimal("140"),
            bull_value=Decimal("180"),
        )
    }

    pdi = evaluate_portfolio_decisions(
        snapshot,
        constitution,
        theses=theses,
        valuations=valuations,
    )
    store = KnowledgeStore(kdir)
    ctx = build_knowledge_context(store, pdi, constitution, as_of_date=date(2026, 12, 1))
    assert "NVDA" in ctx.dossier_summaries
    assert any(card.id == "LSN-MOAT" for card in ctx.matched_lessons.get("NVDA", []))

    briefing = generate_daily_briefing(snapshot, pdi, constitution, knowledge_context=ctx)
    assert "投研档案与历史教训上下文" in briefing.html_body
    assert "数据中心算力软件栈形成双边网络效应" in briefing.html_body
    assert "LSN-MOAT" in briefing.html_body

    challenge = generate_pre_trade_challenge(
        symbol="NVDA",
        proposed_action="Strong Buy",
        snapshot=snapshot,
        constitution=constitution,
        valuation=valuations["NVDA"],
        thesis=theses["NVDA"],
    )
    assert len(challenge.questions) == 5
    assert len(challenge.feynman_check) >= 2
    assert any("费曼" in item for item in challenge.feynman_check)


def test_30d_observation_mode_and_workflow_yaml() -> None:
    stale = find_stale_broker_snapshots(
        {"ROBINHOOD": "2026-10-15"},
        reference_date=date(2026, 12, 1),
        max_age_days=30,
    )
    assert stale == [("ROBINHOOD", date(2026, 10, 15), 47)]

    constitution = load_constitution("config/investment_constitution.yaml")
    snapshot = _build_snapshot(
        as_of_date=date(2026, 12, 1),
        broker_basis_date=date(2026, 10, 15),
        nvda_price=Decimal("100"),
    )
    valuations = {
        "NVDA": ValuationAnchor(
            symbol="NVDA",
            bear_value=Decimal("85"),
            base_value=Decimal("140"),
            bull_value=Decimal("180"),
        )
    }
    pdi = evaluate_portfolio_decisions(snapshot, constitution, valuations=valuations)
    briefing = generate_daily_briefing(snapshot, pdi, constitution)

    assert "观察模式" in briefing.subject
    assert briefing.is_no_action is True
    assert "观察暂停" in briefing.html_body
    assert "暂停买卖卡" in briefing.subject

    wf_path = Path(".github/workflows/record_decision.yml")
    assert wf_path.is_file()
    parsed = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    assert "workflow_dispatch" in (parsed.get("on") or parsed.get(True, {}))
    assert "record-decision" in parsed["jobs"]
