---
name: industry-first-satellite
description: >
  Industry-First (L0-L3) anti-FOMO satellite research workflow for Personal Investment Agent
  (PRD v1.5 §3.1). Use when discovering, comparing, or reviewing high-potential industries,
  profit pools, broad low-cost sector ETFs vs 3-5 industry leaders, or tracking 2-quarter
  industry hypotheses before committing real capital.
---

# Industry-First Satellite Research (L0–L3)

For a busy engineer who wants satellite upside without FOMO or chasing narrow thematic hype ETFs, follow the **four-stage Industry-First funnel** before committing capital:

## Guardrails (Non-Negotiable)
1. **Active Cap (2–3 tracks max):** Maintain at most 2–3 `status: active` files in `knowledge/industries/`. If a track has no thesis strengthening after 2 quarters or triggers an industry Kill Criterion, mark it `archived` or `invalidated` before adding a new one.
2. **No High-Decay / Narrow Hype ETFs:** Broad low-cost sector ETFs are explicitly allowed as a sensible satellite proxy when individual winners are hard to pick; leveraged or narrow thematic decay ETFs prohibited by `config/investment_constitution.yaml` remain strictly forbidden.
3. **Read-Only First:** Do not mutate `config/investment_constitution.yaml` from industry research.

## L0 → L3 Workflow

### L0: Track Selection (`knowledge/industries/`)
1. Check current `knowledge/industries/*.md` files. Count `status: active` tracks.
2. If already at 3 active tracks, review which existing track has gone stale or lost conviction before opening a new file.
3. Initialize `knowledge/industries/<slug>.md` from `knowledge/industries/_template.md`.

### L1: Low-Complexity Industry Pulse & 1-Page Trend Card (PRD v1.8)
Before drafting qualitative analysis, run the free-source Layer 1 scanner:
```bash
uv run python -m investment_agent industry-pulse <ETF> --peers <A,B,C,D> --format markdown
```
Produce or incrementally update the 4 core blocks in `knowledge/industries/<slug>.md`:
1. **1-Page Plain-English Business Logic**: What structural demand drives 5–10 year revenue and FCF growth? What breaks the thesis?
2. **Value-Chain Profit Pool Map**: Compare Upstream / Midstream / Downstream gross margins, ROIC, FCF stability, and pricing power (pre-filled from `industry-pulse`).
3. **Broad Low-Cost Sector ETF vs 3–5 Leaders Table**: Compare expense ratio / ROIC, FCF durability, and valuation sanity. Explicitly decide whether to express the theme via a broad sector ETF or promote 1–2 leaders to L2.
4. **Industry-Level Kill Criteria**: 2–3 measurable indicators that invalidate the entire sector thesis.

Set Frontmatter `trend_regime` (`STRUCTURAL_TAILWIND` | `CYCLICAL_BOTTOMING` | `PEAK_OVERHEATED` | `STRUCTURAL_HEADWIND` | `UNKNOWN`) and `one_line_trend`.
- **Advisory-Only Boundary**: Recommended before opening a new satellite stock dossier, but **non-blocking** (missing `industry_slug` emits only a Warning in `validate-dossiers`). `trend_regime` is **pure reference context** and never alters individual stock gate signals.

### L2: Handoff to `value-investing` (`skill/SKILL.md`)
For promoted candidate leaders only:
- Invoke the main `value-investing` pipeline (v1.4.0) and link `industry_slug` in the dossier Frontmatter.
- Complete the **5-Card Traffic-Light Checkup** and **Feynman Check** in `knowledge/dossiers/<TICKER>.md`.

### L3: Two-Earnings-Quarter Hypothesis Tracking (No 90-Day Price Race)
- Abandon 90-day pure-price paper-trading races (easily fooled by short-term momentum).
- Track core operating assumptions across **2 consecutive earnings quarters** (`Q+1`, `Q+2`) and compare fundamental execution against the broad sector ETF before allocating real capital.
