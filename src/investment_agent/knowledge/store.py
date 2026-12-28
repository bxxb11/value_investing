"""Minimalist Git-backed store for knowledge/dossiers/ and knowledge/overrides.yaml (PRD v1.6)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml

from investment_agent.decisions.journal import DecisionLog
from investment_agent.knowledge.models import (
    DossierSummary,
    IndustryTrackSummary,
    ScopedOverride,
    UnfreezeCondition,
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


def _parse_opt_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        dec = Decimal(str(val))
    except InvalidOperation:
        return None
    return dec if dec > Decimal("0") else None


def _parse_signed_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except InvalidOperation:
        return None


class KnowledgeStore:
    """Read/write store for ``knowledge/`` (dossiers + overrides.yaml)."""

    def __init__(self, root: Path | str = Path("knowledge")) -> None:
        self.root = Path(root)

    @property
    def overrides_path(self) -> Path:
        return self.root / "overrides.yaml"

    @property
    def decision_logs_path(self) -> Path:
        return self.root / "ledger" / "decision_logs.jsonl"

    @property
    def dossiers_dir(self) -> Path:
        return self.root / "dossiers"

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
            "version": "1.6",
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
            sym = str(meta.get("ticker") or meta.get("symbol") or path.stem).strip().upper()
            one_line = (
                str(meta.get("one_line_thesis") or "").strip()
                or _extract_first_section_line(body, "## 1.")
            )
            tags_raw = meta.get("tags") or []
            tags = [str(t).strip().lower() for t in tags_raw] if isinstance(tags_raw, list) else []
            cb_raw = meta.get("circuit_breaker_flags") or []
            cb_flags = (
                [str(f).strip() for f in cb_raw if str(f).strip()]
                if isinstance(cb_raw, list)
                else []
            )
            uf_raw = meta.get("unfreeze_conditions") or []
            unfreeze_conditions: list[UnfreezeCondition] = []
            if isinstance(uf_raw, list):
                for item in uf_raw:
                    if isinstance(item, dict) and str(item.get("condition") or "").strip():
                        unfreeze_conditions.append(
                            UnfreezeCondition(
                                condition=str(item.get("condition")).strip(),
                                status=str(item.get("status") or "pending").strip().lower(),
                                verification_source=str(
                                    item.get("verification_source") or ""
                                ).strip(),
                            )
                        )
                    elif isinstance(item, str) and item.strip():
                        unfreeze_conditions.append(UnfreezeCondition(condition=item.strip()))
            buy_zone = _parse_opt_decimal(meta.get("buy_zone_price"))
            if buy_zone is None and isinstance(meta.get("valuation_anchors"), dict):
                buy_zone = _parse_opt_decimal(meta["valuation_anchors"].get("buy_zone_price"))
            raw_conf = str(meta.get("percentile_confidence") or "MISSING").strip().upper()
            if raw_conf not in {"HIGH", "LOW", "MISSING"}:
                raw_conf = "MISSING"
            primary_metric = str(
                meta.get("primary_gate_metric") or meta.get("valuation_anchor_metric") or ""
            ).strip()
            rt_concerns_raw = meta.get("red_team_concerns") or []
            rt_concerns = (
                [str(c).strip() for c in rt_concerns_raw if str(c).strip()]
                if isinstance(rt_concerns_raw, list)
                else []
            )
            summaries[sym] = DossierSummary(
                symbol=sym,
                asset_track=str(meta.get("asset_track") or "SATELLITE_STOCK").strip().upper(),
                status=str(meta.get("status") or "healthy").strip().lower(),
                one_line_thesis=one_line,
                profit_engine=str(meta.get("profit_engine") or "").strip(),
                effective_window_start=str(meta.get("effective_window_start") or "").strip(),
                window_locked_in_dossier=bool(meta.get("window_locked_in_dossier", False)),
                primary_gate_metric=primary_metric,
                percentile_confidence=raw_conf,
                buy_zone_price=buy_zone,
                business_cyclicality=str(meta.get("business_cyclicality") or "").strip().upper(),
                circuit_breaker_flags=cb_flags,
                unfreeze_conditions=unfreeze_conditions,
                research_signal=str(meta.get("research_signal") or "").strip().upper(),
                last_reviewed=_parse_opt_date(meta.get("last_reviewed")),
                valid_until=_parse_opt_date(meta.get("valid_until")),
                next_review_after=_parse_opt_date(meta.get("next_review_after")),
                guidance_trend=str(meta.get("guidance_trend") or "").strip().upper(),
                roic_ttm_pct=_parse_signed_decimal(meta.get("roic_ttm_pct")),
                net_share_change_3y_pct=_parse_signed_decimal(meta.get("net_share_change_3y_pct")),
                sbc_pct_of_fcf=_parse_signed_decimal(meta.get("sbc_pct_of_fcf")),
                red_team_status=str(meta.get("red_team_status") or "").strip().upper(),
                red_team_concerns=rt_concerns,
                tags=tags,
            )
        return summaries

    def validate_dossier_file(self, path: Path) -> list[str]:
        """Validate a single dossier Markdown file against the strict Frontmatter contract."""
        errors: list[str] = []
        text = path.read_text(encoding="utf-8")
        meta, _body = _parse_frontmatter(text)
        if not meta:
            return [f"{path.name}: 缺少有效的 YAML Frontmatter (--- ... ---)"]

        ticker = str(meta.get("ticker") or meta.get("symbol") or "").strip().upper()
        if not ticker or ticker == "TICKER":
            errors.append(f"{path.name}: 缺少有效 ticker 字段")

        track = str(meta.get("asset_track") or "").strip().upper()
        if track not in {"CORE_ETF", "SATELLITE_STOCK"}:
            errors.append(
                f"{path.name}: asset_track='{track}' 非法（仅允许 CORE_ETF / SATELLITE_STOCK）"
            )

        status = str(meta.get("status") or "").strip().lower()
        if status not in {"healthy", "watch", "deteriorating", "invalidated"}:
            errors.append(f"{path.name}: status='{status}' 非法")

        signal = str(meta.get("research_signal") or "").strip().upper()
        allowed_signals = {
            "CIRCUIT_BREAKER_HOLD",
            "GRAY_DATA_MISSING",
            "YELLOW_ANTI_FOMO",
            "GREEN_BUY_ZONE",
        }
        if signal not in allowed_signals:
            errors.append(
                f"{path.name}: research_signal='{signal}' 非法（仅允许 {sorted(allowed_signals)}）"
            )

        conf = str(meta.get("percentile_confidence") or "").strip().upper()
        if conf not in {"HIGH", "LOW", "MISSING"}:
            errors.append(f"{path.name}: percentile_confidence='{conf}' 非法")

        if _parse_opt_date(meta.get("last_reviewed")) is None:
            errors.append(f"{path.name}: 缺少有效 ISO 日期 last_reviewed")
        if _parse_opt_date(meta.get("valid_until")) is None:
            errors.append(f"{path.name}: 缺少有效 ISO 日期 valid_until")

        guidance = str(meta.get("guidance_trend") or "").strip().upper()
        if guidance and guidance not in {"RAISED", "INLINE", "CUT", "MISSING"}:
            errors.append(f"{path.name}: guidance_trend='{guidance}' 非法")

        rt_status = str(meta.get("red_team_status") or "").strip().upper()
        if rt_status and rt_status not in {"PASSED", "CONCERNS_UNRESOLVED", "SKIPPED"}:
            errors.append(f"{path.name}: red_team_status='{rt_status}' 非法")

        # Cross-field consistency guardrails
        if signal == "CIRCUIT_BREAKER_HOLD":
            uf = meta.get("unfreeze_conditions") or []
            if not isinstance(uf, list) or len(uf) == 0:
                errors.append(
                    f"{path.name}: CIRCUIT_BREAKER_HOLD 必须填写对称解封条件 unfreeze_conditions"
                )

        if signal == "GREEN_BUY_ZONE":
            if conf != "HIGH":
                errors.append(f"{path.name}: GREEN_BUY_ZONE 要求 percentile_confidence == HIGH")
            if _parse_opt_decimal(meta.get("buy_zone_price")) is None:
                errors.append(f"{path.name}: GREEN_BUY_ZONE 必须填写正数 buy_zone_price")
            if guidance == "CUT":
                errors.append(
                    f"{path.name}: guidance_trend=CUT 时禁止标为 GREEN_BUY_ZONE（严禁接飞刀）"
                )
            if rt_status == "CONCERNS_UNRESOLVED":
                errors.append(
                    f"{path.name}: red_team_status=CONCERNS_UNRESOLVED 时禁止标为 GREEN_BUY_ZONE"
                )

        return errors

    def validate_all_dossiers(self) -> dict[str, list[str]]:
        """Validate all non-template dossier files in ``knowledge/dossiers/``."""
        results: dict[str, list[str]] = {}
        if not self.dossiers_dir.is_dir():
            return results
        for path in sorted(self.dossiers_dir.glob("*.md")):
            if path.name.startswith("_") or path.name.startswith("."):
                continue
            errs = self.validate_dossier_file(path)
            if errs:
                results[path.name] = errs
        return results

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
