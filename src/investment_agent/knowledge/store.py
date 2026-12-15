"""Git-backed YAML/JSONL/Frontmatter store for knowledge/ with graceful fallback."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from investment_agent.decisions.journal import DecisionLog
from investment_agent.knowledge.models import (
    DossierSummary,
    IndustryTrackSummary,
    LessonCard,
    OutcomeRecord,
    RecommendationLedgerEntry,
    ScopedOverride,
)
from investment_agent.knowledge.overrides import validate_override_ttl


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse lightweight YAML frontmatter delimited by ``---`` lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text
    fm_raw = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :])
    parsed = yaml.safe_load(fm_raw) or {}
    return (parsed if isinstance(parsed, dict) else {}), body


def _extract_first_section_line(body: str, heading_prefix: str) -> str:
    """Extract the first non-empty line under a markdown section starting with prefix."""
    in_section = False
    for raw in body.splitlines():
        stripped = raw.strip()
        if stripped.startswith("## "):
            if in_section:
                break
            if stripped.lower().startswith(heading_prefix.lower()):
                in_section = True
            continue
        if (
            in_section
            and stripped
            and not stripped.startswith("|")
            and not stripped.startswith("<!--")
        ):
            return stripped.lstrip("- ").strip()
    return ""


def _parse_opt_date(val: Any) -> date | None:
    if not val:
        return None
    if isinstance(val, date):
        return val
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


class KnowledgeStore:
    """Read/write store for ``knowledge/``; gracefully returns empty when directory is absent."""

    def __init__(self, root: Path | str = Path("knowledge")) -> None:
        self.root = Path(root)

    @property
    def overrides_path(self) -> Path:
        return self.root / "overrides.yaml"

    @property
    def recommendations_path(self) -> Path:
        return self.root / "ledger" / "recommendations.jsonl"

    @property
    def decision_logs_path(self) -> Path:
        return self.root / "ledger" / "decision_logs.jsonl"

    @property
    def dossiers_dir(self) -> Path:
        return self.root / "dossiers"

    @property
    def lessons_dir(self) -> Path:
        return self.root / "lessons"

    @property
    def outcomes_path(self) -> Path:
        return self.root / "ledger" / "outcomes.jsonl"

    @property
    def industries_dir(self) -> Path:
        return self.root / "industries"

    def load_overrides(self) -> list[ScopedOverride]:
        if not self.overrides_path.is_file():
            return []
        raw = yaml.safe_load(self.overrides_path.read_text(encoding="utf-8")) or {}
        items = raw.get("overrides") if isinstance(raw, dict) else []
        if not isinstance(items, list):
            return []
        return [ScopedOverride.model_validate(item) for item in items]

    def save_overrides(self, overrides: list[ScopedOverride]) -> None:
        self.overrides_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": "1.0",
            "overrides": [ov.model_dump(mode="json") for ov in overrides],
        }
        self.overrides_path.write_text(
            yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )

    def append_override(
        self,
        override: ScopedOverride,
        *,
        max_ttl_days: int = 180,
    ) -> list[ScopedOverride]:
        validate_override_ttl(override, max_ttl_days=max_ttl_days)
        existing = self.load_overrides()
        existing = [ov for ov in existing if ov.id != override.id]
        existing.append(override)
        self.save_overrides(existing)
        return existing

    def load_recommendations(self) -> list[RecommendationLedgerEntry]:
        if not self.recommendations_path.is_file():
            return []
        entries: list[RecommendationLedgerEntry] = []
        for line in self.recommendations_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped:
                entries.append(RecommendationLedgerEntry.model_validate_json(stripped))
        return entries

    def append_recommendations(self, entries: list[RecommendationLedgerEntry]) -> int:
        if not entries:
            return 0
        existing_ids = {item.rec_id for item in self.load_recommendations()}
        to_write = [e for e in entries if e.rec_id not in existing_ids]
        if not to_write:
            return 0
        self.recommendations_path.parent.mkdir(parents=True, exist_ok=True)
        with self.recommendations_path.open("a", encoding="utf-8") as handle:
            for item in to_write:
                handle.write(item.model_dump_json() + "\n")
        return len(to_write)

    def load_outcomes(self) -> list[OutcomeRecord]:
        if not self.outcomes_path.is_file():
            return []
        entries: list[OutcomeRecord] = []
        for line in self.outcomes_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped:
                entries.append(OutcomeRecord.model_validate_json(stripped))
        return entries

    def append_outcomes(self, entries: list[OutcomeRecord]) -> int:
        if not entries:
            return 0
        existing_ids = {item.outcome_id for item in self.load_outcomes()}
        to_write = [e for e in entries if e.outcome_id not in existing_ids]
        if not to_write:
            return 0
        self.outcomes_path.parent.mkdir(parents=True, exist_ok=True)
        with self.outcomes_path.open("a", encoding="utf-8") as handle:
            for item in to_write:
                handle.write(item.model_dump_json() + "\n")
        return len(to_write)

    def load_decision_logs(self) -> list[DecisionLog]:
        if not self.decision_logs_path.is_file():
            return []
        entries: list[DecisionLog] = []
        for line in self.decision_logs_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped:
                entries.append(DecisionLog.model_validate_json(stripped))
        return entries

    def append_decision_log(self, entry: DecisionLog) -> None:
        self.decision_logs_path.parent.mkdir(parents=True, exist_ok=True)
        with self.decision_logs_path.open("a", encoding="utf-8") as handle:
            handle.write(entry.model_dump_json() + "\n")

    def load_dossiers(self) -> dict[str, DossierSummary]:
        if not self.dossiers_dir.is_dir():
            return {}
        summaries: dict[str, DossierSummary] = {}
        for path in sorted(self.dossiers_dir.glob("*.md")):
            if path.name.startswith("_") or path.name.startswith("."):
                continue
            meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
            sym = str(meta.get("symbol") or path.stem).strip().upper()
            one_line = (
                str(meta.get("one_line_thesis") or "").strip()
                or _extract_first_section_line(body, "## 1.")
            )
            tags_raw = meta.get("tags") or []
            tags = [str(t).strip().lower() for t in tags_raw] if isinstance(tags_raw, list) else []
            summaries[sym] = DossierSummary(
                symbol=sym,
                status=str(meta.get("status") or "healthy"),
                one_line_thesis=one_line,
                last_reviewed=_parse_opt_date(meta.get("last_reviewed")),
                next_review_after=_parse_opt_date(meta.get("next_review_after")),
                tags=tags,
            )
        return summaries

    def load_lessons(self) -> list[LessonCard]:
        if not self.lessons_dir.is_dir():
            return []
        cards: list[LessonCard] = []
        for path in sorted(self.lessons_dir.glob("*.md")):
            if path.name.startswith("_") or path.name.startswith("."):
                continue
            meta, body = _parse_frontmatter(path.read_text(encoding="utf-8"))
            if not meta.get("id") and not meta.get("title"):
                continue
            summary = (
                _extract_first_section_line(body, "## 核心观察")
                or _extract_first_section_line(body, "## 行动启发")
            )
            if not summary:
                plain = re.sub(r"^#+\s*", "", body.strip()).splitlines()
                summary = plain[0].strip() if plain else ""
            cards.append(
                LessonCard(
                    id=str(meta.get("id") or path.stem),
                    title=str(meta.get("title") or path.stem),
                    status=str(meta.get("status") or "draft"),
                    confidence=str(meta.get("confidence") or "medium"),
                    applies_to_tags=[
                        str(t).strip().lower() for t in (meta.get("applies_to_tags") or [])
                    ],
                    applies_to_rules=[
                        str(r).strip() for r in (meta.get("applies_to_rules") or [])
                    ],
                    summary=summary,
                    review_after=_parse_opt_date(meta.get("review_after")),
                )
            )
        return cards

    def load_industries(self) -> list[IndustryTrackSummary]:
        if not self.industries_dir.is_dir():
            return []
        tracks: list[IndustryTrackSummary] = []
        for path in sorted(self.industries_dir.glob("*.md")):
            if path.name.startswith("_") or path.name.startswith("."):
                continue
            meta, _ = _parse_frontmatter(path.read_text(encoding="utf-8"))
            tracks.append(
                IndustryTrackSummary(
                    slug=str(meta.get("slug") or path.stem),
                    name=str(meta.get("name") or path.stem),
                    status=str(meta.get("status") or "active"),
                    started_at=_parse_opt_date(meta.get("started_at")),
                    next_review_after=_parse_opt_date(meta.get("next_review_after")),
                    etf_proxies=[str(x).upper() for x in (meta.get("etf_proxies") or [])],
                    candidate_leaders=[
                        str(x).upper() for x in (meta.get("candidate_leaders") or [])
                    ],
                )
            )
        return tracks
