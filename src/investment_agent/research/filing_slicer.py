"""Layer 1 SEC EDGAR 10-K/10-Q/8-K On-Demand Section Slicer with Local File Cache."""

from __future__ import annotations

import hashlib
import re
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import httpx

from investment_agent.data_sources.sec_edgar import _SEC_SUBMISSIONS_URL_TMPL, SecEdgarClient
from investment_agent.research.models import FilingSectionSlice, FilingSliceResult

_DEFAULT_CACHE_DIR = Path.home() / ".cache" / "investment_agent" / "sec_filings"

# Regex patterns for standard SEC filing sections (case-insensitive)
_SECTION_PATTERNS: dict[str, tuple[str, list[str]]] = {
    "item1": (
        "Item 1. Business",
        [
            r"(?:^|\n)\s*ITEM\s+1[\.\s—\-:]*BUSINESS\b",
            r"(?:^|\n)\s*ITEM\s+1\b[^\n]{0,40}BUSINESS",
        ],
    ),
    "item1a": (
        "Item 1A. Risk Factors",
        [
            r"(?:^|\n)\s*ITEM\s+1A[\.\s—\-:]*RISK\s+FACTORS\b",
            r"(?:^|\n)\s*ITEM\s+1A\b[^\n]{0,40}RISK\s+FACTORS",
        ],
    ),
    "item7": (
        "Item 7. Management's Discussion and Analysis (MD&A)",
        [
            r"(?:^|\n)\s*ITEM\s+7[\.\s—\-:]*MANAGEMENT['’]?S\s+DISCUSSION",
            r"(?:^|\n)\s*ITEM\s+2[\.\s—\-:]*MANAGEMENT['’]?S\s+DISCUSSION",
            r"(?:^|\n)\s*MANAGEMENT['’]?S\s+DISCUSSION\s+AND\s+ANALYSIS",
        ],
    ),
    "segments": (
        "Segment Information / Operating Segments Note",
        [
            r"(?:^|\n)\s*NOTE\s+\d+[^\n]{0,40}SEGMENT",
            r"(?:^|\n)\s*SEGMENT\s+(?:AND\s+GEOGRAPHIC\s+)?(?:INFORMATION|REPORTING|RESULTS)",
            r"\bSEGMENT\s+AND\s+GEOGRAPHIC\s+INFORMATION\b",
            r"\bOPERATING\s+SEGMENTS\b",
        ],
    ),
    "guidance": (
        "Guidance / Financial Outlook",
        [
            r"\b(?:FINANCIAL\s+OUTLOOK|BUSINESS\s+OUTLOOK|GUIDANCE)\b",
            r"\b(?:FISCAL\s+YEAR\s+\d{4}\s+OUTLOOK|QUARTER\s+OUTLOOK|EXPECTS\s+REVENUE)\b",
        ],
    ),
}


class _PlainTextHTMLParser(HTMLParser):
    """Minimal stdlib HTML-to-text converter preserving paragraph line breaks."""

    _BLOCK_TAGS = frozenset({"p", "div", "tr", "li", "h1", "h2", "h3", "h4", "br", "table"})
    _CELL_TAGS = frozenset({"td", "th"})
    _SKIP_TAGS = frozenset({"script", "style", "head"})

    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0:
            if t in self._BLOCK_TAGS:
                self._chunks.append("\n")
            elif t in self._CELL_TAGS:
                self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0:
            if t in self._BLOCK_TAGS:
                self._chunks.append("\n")
            elif t in self._CELL_TAGS:
                self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        raw = raw.replace("\xa0", " ")
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        non_empty = [line for line in lines if line]
        return "\n".join(non_empty)


def html_to_clean_text(html_content: str) -> str:
    """Strip HTML/XBRL tags into compact readable plain text."""
    parser = _PlainTextHTMLParser()
    parser.feed(html_content)
    return parser.get_text()


def _find_best_section_match(text: str, patterns: list[str]) -> int | None:
    """Locate section body start, skipping early TOC hits when multiple matches exist."""
    matches: list[int] = []
    for pat in patterns:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            matches.append(m.start())
    if not matches:
        return None
    matches.sort()
    # In SEC 10-K/10-Q filings, the first hit is frequently in the Table of Contents (< 12% of doc).
    # Prefer the first hit after the TOC if multiple occurrences exist.
    toc_cutoff = min(int(len(text) * 0.12), 18000)
    body_hits = [pos for pos in matches if pos >= toc_cutoff]
    return body_hits[0] if body_hits else matches[0]


def slice_filing_html(
    html_content: str,
    *,
    ticker: str,
    form_type: str,
    sections: list[str] | None = None,
    max_chars_per_section: int = 6000,
    as_of: date | None = None,
    filing_date: date | None = None,
    accession_number: str = "",
    source_url: str = "",
    cik: str | None = None,
) -> FilingSliceResult:
    """Slice an SEC filing HTML/text document into targeted sections within a strict char budget."""
    clean_text = html_to_clean_text(html_content) if "<" in html_content else html_content
    requested = [s.strip().lower() for s in (sections or ["item1", "item1a", "item7", "segments"])]
    slices: list[FilingSectionSlice] = []
    warnings: list[str] = []

    for sec_key in requested:
        spec = _SECTION_PATTERNS.get(sec_key)
        if spec is None:
            supported = ", ".join(_SECTION_PATTERNS.keys())
            warnings.append(f"未知切片章节 '{sec_key}'，支持: {supported}")
            continue
        title, patterns = spec
        start_pos = _find_best_section_match(clean_text, patterns)
        if start_pos is None:
            warnings.append(f"未在 {form_type} 中定位到章节 {title} ({sec_key})。")
            continue

        # Grab a bounded slice starting at start_pos (for guidance, include brief lead-in context)
        lead_in = min(300, max_chars_per_section // 4) if sec_key == "guidance" else 0
        slice_start = max(0, start_pos - lead_in)
        raw_chunk = clean_text[slice_start : slice_start + max_chars_per_section + 1]
        truncated = len(raw_chunk) > max_chars_per_section
        content = raw_chunk[:max_chars_per_section].rstrip()
        if truncated:
            content += "\n... [TRUNCATED BY TOKEN BUDGET]"

        slices.append(
            FilingSectionSlice(
                section_key=sec_key,
                title=title,
                char_count=len(content),
                approx_tokens=max(1, len(content) // 4),
                truncated=truncated,
                content=content,
            )
        )

    return FilingSliceResult(
        ticker=ticker.strip().upper(),
        cik=cik,
        as_of=as_of or date.today(),
        form_type=form_type.upper(),
        filing_date=filing_date,
        accession_number=accession_number,
        source_url=source_url,
        total_document_chars=len(clean_text),
        slices=slices,
        warnings=warnings,
    )


class SecFilingSlicer:
    """Fetches and caches SEC EDGAR 10-K/10-Q/8-K primary documents strictly <= as_of."""

    def __init__(
        self,
        *,
        sec_client: SecEdgarClient | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.sec_client = sec_client or SecEdgarClient()
        self.cache_dir = cache_dir or _DEFAULT_CACHE_DIR

    def _download_text_cached(self, url: str) -> str:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24] + ".html"
        cache_path = self.cache_dir / cache_key
        if cache_path.is_file():
            return cache_path.read_text(encoding="utf-8", errors="ignore")

        headers = {
            "User-Agent": self.sec_client.user_agent,
            "Accept": "text/html,application/xhtml+xml",
        }
        if self.sec_client._client is not None:
            resp = self.sec_client._client.get(url, headers=headers, timeout=30.0)
        else:
            with httpx.Client(timeout=30.0, follow_redirects=True) as http:
                resp = http.get(url, headers=headers)
        resp.raise_for_status()
        text = resp.text
        cache_path.write_text(text, encoding="utf-8")
        return text

    def fetch_and_slice(
        self,
        ticker: str,
        *,
        form_type: str = "10-K",
        sections: list[str] | None = None,
        as_of: date | None = None,
        max_chars_per_section: int = 6000,
    ) -> FilingSliceResult:
        ref_date = as_of or date.today()
        sym = ticker.strip().upper()
        target_form = form_type.strip().upper()

        cik = self.sec_client.lookup_cik(sym)
        if not cik:
            return FilingSliceResult(
                ticker=sym,
                as_of=ref_date,
                form_type=target_form,
                warnings=[f"无法在 SEC EDGAR 解析 {sym} 对应的 CIK。"],
            )

        sub_url = _SEC_SUBMISSIONS_URL_TMPL.format(cik=cik)
        payload: dict[str, Any] = self.sec_client._get_json(sub_url, timeout=15.0)
        recent = payload.get("filings", {}).get("recent", {})
        forms = recent.get("form") or []
        filing_dates = recent.get("filingDate") or []
        accessions = recent.get("accessionNumber") or []
        primary_docs = recent.get("primaryDocument") or []

        chosen_idx: int | None = None
        chosen_date: date | None = None
        for idx, raw_form in enumerate(forms):
            if str(raw_form or "").strip().upper() != target_form:
                continue
            raw_dt = filing_dates[idx] if idx < len(filing_dates) else ""
            try:
                f_dt = date.fromisoformat(str(raw_dt)[:10])
            except ValueError:
                continue
            if f_dt <= ref_date:
                chosen_idx = idx
                chosen_date = f_dt
                break

        if chosen_idx is None:
            return FilingSliceResult(
                ticker=sym,
                cik=cik,
                as_of=ref_date,
                form_type=target_form,
                warnings=[f"截至 {ref_date.isoformat()} 未找到 {sym} 的 {target_form} 财报。"],
            )

        acc_raw = str(accessions[chosen_idx])
        acc_nodash = acc_raw.replace("-", "")
        primary_doc = str(primary_docs[chosen_idx])
        cik_int = str(int(cik))
        doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{primary_doc}"

        html_text = self._download_text_cached(doc_url)
        return slice_filing_html(
            html_text,
            ticker=sym,
            form_type=target_form,
            sections=sections,
            max_chars_per_section=max_chars_per_section,
            as_of=ref_date,
            filing_date=chosen_date,
            accession_number=acc_raw,
            source_url=doc_url,
            cik=cik,
        )
