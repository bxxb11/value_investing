# Capital Allocation Framework Reference

## 1. ROIC vs WACC Spread Analysis (Weight: 30%)

### ROIC Calculation
```
ROIC = NOPAT / Invested Capital

NOPAT = EBIT × (1 - Effective Tax Rate)

Invested Capital = Total Equity + Total Debt - Excess Cash
                 = Total Assets - Non-Interest-Bearing Current Liabilities - Excess Cash
```

**Excess Cash** = Cash & Equivalents - max(2% of Revenue, estimated operating cash needs)

### WACC Estimation
Reference `industry-research-v2/references/valuation-template.md` for full WACC methodology.
Quick guide:
| Risk Profile | Typical WACC Range |
|-------------|-------------------|
| Ultra-low (regulated utility) | 6-8% |
| Low (large-cap stable) | 8-9% |
| Moderate (growth company) | 9-11% |
| High (small-cap, cyclical) | 11-13% |
| Very high (pre-profit, speculative) | 13-16% |

### ROIC vs WACC History Template
| Year | ROIC | Est. WACC | Spread | Value Creation? |
|------|------|-----------|--------|----------------|
| 20XX | XX% | XX% | +/-XX% | Yes/No |
| 20XX-1 | | | | |
| 20XX-2 | | | | |
| ... (5-10 years) | | | | |

### Grading
| ROIC-WACC Spread | Consistency | Grade |
|-----------------|-------------|-------|
| > 10% average | 8+ of 10 years positive | **A** — Exceptional value creator |
| 5-10% average | 7+ of 10 years positive | **B** — Strong value creator |
| 2-5% average | 6+ of 10 years positive | **C** — Adequate, earning above cost of capital |
| 0-2% average | Inconsistent | **D** — Marginal, barely covering cost of capital |
| Negative average | Frequent negative spreads | **F** — Value destroyer |

**Trend matters**: A company with ROIC trending from 8% to 15% (improving) is more attractive
than one trending from 20% to 12% (deteriorating), even if the latter has a higher average.

---

## 2. M&A Track Record (Weight: 25%)

### Acquisition Analysis Template
| Acquisition | Year | Price ($M) | EV/EBITDA Paid | Revenue at Acq | Revenue Now | Strategic Fit | Integration | Value Created? |
|------------|------|-----------|---------------|---------------|------------|--------------|-------------|---------------|
| [Name] | 20XX | $XXX | XXx | $XXX | $XXX | High/Med/Low | Good/Mixed/Poor | Yes/No/TBD |

### How to Assess Each Acquisition
1. **Price discipline**: What multiple was paid vs industry average at the time?
   - Paid below industry avg → disciplined
   - Paid above industry avg → investigate strategic premium justification
   - Paid at cycle peak multiples → red flag

2. **Strategic fit**: Does the acquisition strengthen the core business?
   - Bolt-on in core market → good (extending capabilities)
   - Adjacent market entry → moderate (requires execution)
   - Unrelated diversification → red flag (empire building)

3. **Integration success**: Did the combined entity achieve synergies?
   - Revenue/margin accretion within 2 years → successful
   - Neutral after 2 years → mixed
   - Goodwill impairment → failed

4. **Post-acquisition retention**: Did key talent and customers stay?

### M&A Red Flags
- Goodwill impairments exceeding 10% of acquisition price
- Serial acquisitions at peak-cycle multiples
- Acquisitions in unrelated businesses (empire building)
- Management bonus tied to revenue (incentivizes M&A for size, not value)
- Executive departures from acquired companies within 12 months
- "Transformative" acquisitions that dramatically change the business

### M&A Green Flags
- Track record of bolt-on acquisitions at reasonable multiples
- Post-acquisition revenue and margin improvement
- Disciplined walk-aways (publicly known deals they chose not to do)
- Integration playbook that's been repeated successfully

### Grading
| Grade | Criteria |
|-------|---------|
| **A** | Most acquisitions clearly value-creating, disciplined pricing, proven integration capability |
| **B** | Mixed but net positive, generally reasonable pricing, no major failures |
| **C** | Neutral — acquisitions neither clearly added nor destroyed value |
| **D** | Net value-destroying, pattern of overpaying, poor integration |
| **F** | Serial value destroyer — empire building, unrelated diversification, consistent overpayment |

---

## 3. Buyback Effectiveness (Weight: 15%)

### Metrics to Calculate

**Net Buyback Yield**:
```
Net Buyback Yield = (Share Repurchases - Stock Issuance) / Average Market Cap
```

**Shares Outstanding Trend**:
```
Annual Dilution = (Shares End of Year - Shares Start of Year) / Shares Start of Year
```

**Buyback Price vs Intrinsic Value**:
- Estimate intrinsic value at the time of buybacks (retrospective)
- Were repurchases concentrated when stock was cheap or expensive?
- Compare buyback activity level to stock price level

### Assessment Framework

| Dimension | Good (A/B) | Neutral (C) | Bad (D/F) |
|-----------|-----------|-------------|----------|
| Volume | Meaningful buybacks (> 2% yield) | Modest (1-2% yield) | None or < 1% |
| Timing | Buys more when stock is cheap | No pattern | Buys more when stock is expensive |
| Net Dilution | Shares outstanding declining | Flat (buybacks offset SBC) | Shares increasing despite buybacks |
| Funding | Funded from free cash flow | Partially from FCF | Funded by debt |

### SBC Offset Check (Critical)
Many companies execute buybacks that merely offset stock-based compensation:
```
True Buyback = Gross Repurchases - SBC Expense
If True Buyback < 0 → Company is diluting shareholders despite "buyback program"
```

### Grading
| Grade | Criteria |
|-------|---------|
| **A** | Significant buybacks at below intrinsic value, shares declining 2%+ annually, FCF-funded |
| **B** | Moderate buybacks, generally good timing, shares flat to slightly declining |
| **C** | Buybacks roughly offset SBC — treading water on dilution |
| **D** | Buybacks at premium prices, or shares still increasing despite buyback program |
| **F** | No buybacks while hoarding excess cash, or debt-funded buybacks at premium prices |

---

## 4. Insider Ownership & Transactions (Weight: 15%)

### Ownership Assessment

| Role | Strong Alignment | Adequate | Weak |
|------|-----------------|----------|------|
| CEO | > 3% outstanding or > 10x salary | 1-3% or 5-10x salary | < 1% and < 3x salary |
| CFO | > 1% or > 5x salary | 0.5-1% or 3-5x salary | < 0.5% and < 2x salary |
| Board (avg) | > $1M per director | $500K-$1M | < $500K |
| Founder-led | Still holds > 5% | 2-5% | < 2% (mostly divested) |

### Transaction Analysis (Form 4 Filings)

| Pattern | Signal | Confidence |
|---------|--------|-----------|
| Cluster buying (3+ insiders buying within 30 days) | Strong bullish — they see value | ★★★ |
| CEO open-market purchase (> $500K) | Bullish — putting personal money at risk | ★★★ |
| Systematic 10b5-1 selling | Neutral — pre-planned, often for diversification | ★☆☆ |
| Discretionary selling spike | Investigate — may be concerning | ★★☆ |
| CEO/CFO selling > 25% of holdings | Red flag — potential loss of confidence | ★★☆ |
| Insider selling immediately before bad news | Severe red flag — potential insider trading | ★★★ |

### Web Search for Insider Data
- "[ticker] insider transactions"
- "[ticker] insider buying selling Form 4"
- "[ticker] insider ownership percentage"
- "SEC EDGAR [ticker] Form 4"

### Grading
| Grade | Criteria |
|-------|---------|
| **A** | High insider ownership, recent cluster buying, founder-led with significant stake |
| **B** | Moderate ownership, balanced transactions, adequate alignment |
| **C** | Low ownership, mostly systematic selling, adequate but uninspiring |
| **D** | Minimal ownership, discretionary selling, weak alignment signals |
| **F** | Near-zero ownership, aggressive selling, or SEC-investigated transactions |

---

## 5. Compensation Alignment (Weight: 15%)

### Pay Structure Analysis (from Proxy Statement / DEF 14A)

| Component | Well-Aligned | Neutral | Misaligned |
|-----------|-------------|---------|-----------|
| Base as % of total comp | < 20% | 20-40% | > 40% |
| STI metrics | ROIC, FCF, EPS | Revenue + margin | Revenue only |
| LTI metrics | Relative TSR + absolute returns | Absolute TSR only | Time-based vesting only |
| Equity vesting | 4+ years | 3 years | < 2 years |
| Clawback provisions | Yes, comprehensive | Yes, limited | No |
| Stock ownership requirement | > 6x salary | 3-6x salary | < 3x or none |

### Red Flags in Compensation
- CEO total comp > 75th percentile of peers without outperformance
- Guaranteed bonuses or minimum payouts regardless of performance
- Option repricing after stock decline
- Change-in-control payments > 3x annual compensation
- Excessive perquisites (personal jets, large tax gross-ups)
- Performance metrics that exclude major cost items (adjusted EBITDA excluding SBC)

### Green Flags
- CEO with below-market salary who holds large equity stake
- Performance metrics aligned with long-term shareholder value (ROIC, FCF per share)
- Vesting tied to absolute and relative performance hurdles
- Board members with meaningful personal investments
- CEO voluntarily reducing compensation during difficult periods

### Grading
| Grade | Criteria |
|-------|---------|
| **A** | Performance-linked pay (ROIC/FCF), long vesting, clawbacks, high ownership requirement, reasonable total comp |
| **B** | Mostly performance-linked, reasonable structure, adequate ownership |
| **C** | Mixed metrics, moderate vesting, standard structure, nothing concerning but nothing impressive |
| **D** | Revenue-focused metrics, short vesting, excessive total comp, weak clawbacks |
| **F** | Egregious pay disconnected from performance, guaranteed payouts, no accountability mechanisms |

---

## 6. Overall Capital Allocation Grade

### Weighted Composite Calculation

| Component | Weight | Grade (numeric) |
|-----------|--------|-----------------|
| ROIC vs WACC Spread | 30% | A=5, B=4, C=3, D=2, F=1 |
| M&A Track Record | 25% | A=5, B=4, C=3, D=2, F=1 |
| Buyback Effectiveness | 15% | A=5, B=4, C=3, D=2, F=1 |
| Insider Alignment | 15% | A=5, B=4, C=3, D=2, F=1 |
| Compensation | 15% | A=5, B=4, C=3, D=2, F=1 |

```
Weighted Score = (ROIC×0.30) + (MA×0.25) + (Buyback×0.15) + (Insider×0.15) + (Comp×0.15)
```

### Score to Grade Conversion
| Weighted Score | Grade |
|---------------|-------|
| 4.0 - 5.0 | **A** |
| 3.0 - 3.9 | **B** |
| 2.0 - 2.9 | **C** |
| 1.5 - 1.9 | **D** |
| 1.0 - 1.4 | **F** |

### Override Rules
- Any single F component → overall grade capped at C (one dimension failure limits the whole)
- ROIC grade F → overall grade capped at D (core value destruction overrides everything)
- M&A grade F + large M&A exposure (goodwill > 30% of assets) → overall grade capped at D
