# Investment Memo Template & Formatting Specification

## Document Settings

### Typography
- **Body text**: Calibri, 11pt, single spacing
- **Headings**: Calibri Light
  - H1 (Section titles): 16pt, bold, dark blue (#1F3864)
  - H2 (Sub-sections): 13pt, bold, dark gray (#333333)
  - H3 (Sub-sub-sections): 11pt, bold, black
- **Table headers**: Calibri, 10pt, bold, white text on dark blue (#1F3864) background
- **Table body**: Calibri, 10pt
- **Captions/footnotes**: Calibri, 9pt, gray (#666666)

### Page Layout
- Margins: 1 inch all sides
- Page numbers: Bottom center
- Header: Company Name (Ticker) — Investment Memo | Date (right-aligned, 9pt, gray)

### Color System for Grades
| Grade | Color | Hex | Usage |
|-------|-------|-----|-------|
| A | Green | #2E7D32 | Strong positive signal |
| B | Blue | #1565C0 | Positive signal |
| C | Yellow/Amber | #F9A825 | Neutral/caution |
| D | Orange | #E65100 | Warning |
| F | Red | #C62828 | Danger/critical |

### Margin of Safety Display
Always bold, prominent, with color coding:
- MoS > 30%: Green (#2E7D32)
- MoS 15-30%: Blue (#1565C0)
- MoS < 15%: Orange (#E65100)
- MoS negative: Red (#C62828)

---

## Section-by-Section Writing Guidelines

### Executive Summary (1 page max)

**Purpose**: Investment committee member should be able to make a preliminary decision
from this page alone.

**Structure**:

**Summary Box** (bordered, shaded background):
```
RECOMMENDATION: [Strong Buy / Buy / Hold / Avoid]
Current Price: $XX  |  Intrinsic Value: $XX - $XX  |  Margin of Safety: XX%
Position Size: XX% of portfolio  |  Conviction: [High / Moderate / Low]
Moat: [None/Narrow/Wide]  |  Earnings Quality: [A-F]  |  Capital Allocation: [A-F]
Contrarian Score: X / 5
```

**3-Sentence Thesis** (after summary box):
- Sentence 1: What the company does and why it's a good business
- Sentence 2: Why it's undervalued (the gap between price and value)
- Sentence 3: What catalyst will close the gap and when

**Warning Box** (only if EQ Grade D/F — red border, red background):
"EARNINGS QUALITY WARNING: This company received a [D/F] grade..."

### Section 1: Investment Thesis

**Lead with**: The thesis as a falsifiable hypothesis.
"We believe [Company] is worth $[X] per share, representing [X]% upside..."

**Key Assumptions**: Numbered list (3-5 items), each one sentence, each falsifiable.
BAD: "The company will continue to grow"
GOOD: "Revenue will grow at 12%+ annually through 2028, driven by 15% expansion
in the enterprise segment (currently 40% of revenue)"

**Variant Perception**: 1-2 paragraphs. Must answer: "What do we see that others don't?"

**Time Horizon**: Specific — "12-18 months" not "long term"

### Section 2: Business Overview

**Length**: 1-2 pages max. This is context, not the analysis.

Include:
- One-paragraph business description
- Revenue breakdown by segment (table or pie chart description)
- Profit breakdown by segment (if different from revenue)
- Industry context (1 paragraph — reference industry-research-v2 if available)
- Key customers, geographic mix

Do NOT include: Full company history, management bios (save for Section 5), product details
unless directly relevant to thesis.

### Section 3: Moat Analysis

**Lead with**: Moat Width classification in bold.

**Moat Scorecard Table** (reproduce from moat-analyst output):
| Moat Source | Score (0-5) | Key Evidence | Trend |
|-------------|-------------|--------------|-------|

**Following the table**: 1 paragraph per moat source with the single most compelling
piece of evidence. Don't repeat the table — add insight.

**Close with**: Durability estimate and top 3 moat risks.

### Section 4: Earnings Quality

**Lead with**: Grade in large, color-coded text.

**Summary table**:
| Metric | Value | Threshold | Status |
|--------|-------|-----------|--------|
| Beneish M-Score | X.XX | > -1.78 = risk | ✅/⚠️ |
| Altman Z-Score | X.XX | < 1.81 = distress | ✅/⚠️ |
| Accrual Ratio | X.X% | > 10% = concern | ✅/⚠️ |
| FCF/NI Ratio (TTM) | X.XX | < 0.8 = concern | ✅/⚠️ |
| Revenue Red Flags | X of 10 | > 2 = investigate | ✅/⚠️ |

**If Grade D/F**: Detailed explanation of every flagged item. This section becomes the
longest in the memo because the reader MUST understand the risk.

### Section 5: Management & Capital Allocation

**Lead with**: Grade in color-coded text.

**Centerpiece**: ROIC vs WACC history table (5-10 years):
| Year | ROIC | WACC | Spread | Value Creation? |
|------|------|------|--------|----------------|

**Following**: M&A highlights (1-2 paragraphs), buyback assessment (1 paragraph),
insider activity (1 paragraph), compensation summary (1 paragraph).

### Section 6: Valuation

**Centerpiece**: Valuation Summary Table:
| Method | Value/Share | Weight | Weighted Value | Notes |
|--------|-----------|--------|---------------|-------|
| EPV | $XX | XX% | $XX | No-growth value |
| Owner Earnings | $XX | XX% | $XX | Buffett method |
| DCF Base | $XX | XX% | $XX | Consensus growth |
| DCF Bull | $XX | — | — | +20% consensus |
| DCF Bear | $XX | — | — | -30% consensus |
| Asset-Based | $XX | XX% | $XX | If applicable |
| **Weighted Intrinsic Value** | | | **$XX** | |
| Current Price | | | $XX | |
| **Margin of Safety** | | | **XX%** | |

**Following**: 1-2 paragraphs per method with key assumptions.
**Reverse DCF**: "The market is currently implying X% growth. Our analysis supports Y%."

### Section 7: Contrarian Analysis

**Lead with**: Contrarian Score prominently displayed.

**Signal table**:
| Signal | Data Point | Score | Interpretation |
|--------|-----------|-------|---------------|

**"Where Consensus Might Be Wrong"**: 2-3 paragraphs (from contrarian-signal-analyst).

### Section 8: Portfolio Fit

Keep concise (half page):
- Position size with rationale (1 sentence)
- Entry strategy (1 sentence)
- Correlation notes (if portfolio context provided)

### Section 9: Risks & Kill Criteria

**Risks Table**:
| # | Risk | Probability | Impact | Mitigation |
|---|------|-----------|--------|-----------|

**Kill Criteria Table** (3-5 items):
| # | Category | Kill Criterion | Current Status | Trigger Level | Action |
|---|----------|---------------|----------------|---------------|--------|

Use red text for Trigger Level column. Include current status so reader sees distance
to trigger.

### Section 10: Monitoring Dashboard

| Metric | Current | Watch Level | Kill Level | Frequency |
|--------|---------|-------------|------------|-----------|

Include 5-8 metrics spanning:
- Financial: Revenue growth, margins, ROIC, FCF (quarterly)
- Moat: Market share, NRR, customer retention (quarterly/annually)
- Management: Insider transactions, M&A activity (ongoing)
- Valuation: P/E vs 5yr avg, MoS (monthly)
- Sentiment: Short interest, analyst revisions (monthly)

### Section 11: Catalyst Timeline

| Timeframe | Event | Probability | Impact | Action if Triggered |
|-----------|-------|-----------|--------|-------------------|

Include 3-5 catalysts ordered by expected timing.

### Sources & References

Group by confidence:
```
★★★ HIGH CONFIDENCE
- [Source 1: SEC filing...]
- [Source 2: Earnings release...]

★★☆ MEDIUM CONFIDENCE
- [Source 3: Analyst report...]

★☆☆ LOW CONFIDENCE
- [Source 4: Industry estimate...]
```

### Appendix
- Detailed financial tables (if extensive)
- Calculation worksheets
- Methodology notes
- Disclaimer: "This analysis is for informational purposes only and does not constitute
  investment advice. Past performance does not guarantee future results."

---

## Length Guidelines

| Output Type | Target Length | When |
|------------|-------------|------|
| Full Investment Memo | 15-25 pages | Complete analysis (Steps 2-8) |
| Focused Analysis | 5-10 pages | Single company, specific request |
| Screening Report | 3-5 pages | Step 1 output |
| Standalone Analysis | 3-5 pages | Single step (e.g., moat only) |
| One-Page Summary | 1 page | Quick reference extraction |

---

## One-Page Summary Template

For quick reference, every full memo should include a one-page summary as the first page:

```
═══════════════════════════════════════════════════
[COMPANY NAME] ([TICKER]) — ONE-PAGE SUMMARY
Date: [YYYY-MM-DD]
═══════════════════════════════════════════════════

RECOMMENDATION: [Strong Buy / Buy / Hold / Avoid]
Price: $XX → Intrinsic Value: $XX (MoS: XX%)
Position: XX% | Conviction: [High/Mod/Low]

THESIS (3 sentences):
[Sentence 1]
[Sentence 2]
[Sentence 3]

QUALITY GRADES:
  Moat: [Width] (X.X/5)
  Earnings Quality: [Grade]
  Capital Allocation: [Grade]
  Contrarian Score: X/5

TOP 3 REASONS TO OWN:
1. [Reason with data point]
2. [Reason with data point]
3. [Reason with data point]

TOP 3 RISKS:
1. [Risk]
2. [Risk]
3. [Risk]

KEY CATALYSTS:
- [Catalyst 1] ([timeframe])
- [Catalyst 2] ([timeframe])

KILL CRITERIA:
- [Most important kill criterion]
- [Second most important]

VARIANT PERCEPTION:
[1-2 sentences on where we differ from consensus]
═══════════════════════════════════════════════════
```
