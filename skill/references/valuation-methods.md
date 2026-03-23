# Valuation Methods Reference

## 1. Earnings Power Value (EPV)

### Purpose
Calculate what the business is worth at ZERO growth — its sustainable earnings
power capitalized at the cost of capital. If EPV > Market Price, you're getting
current operations for free; growth is a bonus.

### Step-by-Step Calculation

**Step 1: Start with trailing EBIT**
```
Trailing EBIT = Revenue (TTM) × Operating Margin (TTM)
```

**Step 2: Normalize for cycle**
```
Normalized EBIT = Current Revenue × Average Operating Margin (5-7 years)
```
Use the longer average to smooth cyclical swings. If the business has structurally
changed (e.g., post-acquisition, post-pivot), use a shorter period.

**Step 3: Adjust for non-recurring items**
Remove from EBIT:
- Restructuring charges (if recurring, they're NOT non-recurring)
- Litigation gains/losses
- Asset sale gains/losses
- One-time impairments
- Add back: unusual one-time costs that depress earnings

```
Adjusted EBIT = Normalized EBIT ± Non-Recurring Adjustments
```

**Step 4: Apply sustainable tax rate**
```
After-Tax Earnings = Adjusted EBIT × (1 - Sustainable Tax Rate)
```
Sustainable Tax Rate = Average effective tax rate over 3-5 years.
If effective rate is artificially low (tax credits expiring, NOLs), use statutory rate.

**Step 5: Add back excess depreciation**
```
Excess Depreciation = Reported D&A - Estimated Maintenance CapEx
Adjusted Earnings = After-Tax Earnings + Excess Depreciation × (1 - Tax Rate)
```
If D&A > Maintenance CapEx, the company is over-depreciating (conservative accounting = good).
If D&A < Maintenance CapEx, the company may be under-investing (use CapEx, not D&A).

**Step 6: Capitalize**
```
Enterprise EPV = Adjusted Earnings / WACC
```

**Step 7: Adjust for non-operating items**
```
Equity EPV = Enterprise EPV + Excess Cash - Total Debt - Preferred Stock - Minority Interest
```
Excess Cash = Total Cash - max(2% of Revenue, estimated operating cash needs)

**Step 8: Per-share value**
```
EPV per Share = Equity EPV / Diluted Shares Outstanding
```

### EPV Interpretation Guide
| Situation | Interpretation |
|-----------|---------------|
| EPV > Market Price | Market is assigning negative value to growth — potential deep value |
| EPV ≈ Market Price | Market prices the business fairly based on current earnings, pays nothing for growth |
| EPV < Market Price | Market is paying for future growth — verify moat supports that growth |
| EPV << Market Price | Significant growth premium — high risk if growth disappoints |

---

## 2. Owner Earnings (Buffett Method)

### Purpose
Calculate the true economic earnings available to owners — cash that can be
extracted without impairing the business.

### Formula
```
Owner Earnings = Net Income
                 + Depreciation & Amortization
                 + Other Non-Cash Charges (SBC, deferred tax changes)
                 - Maintenance Capital Expenditures
                 - Normalized Working Capital Increases
```

### Maintenance CapEx Estimation

Maintenance CapEx is the spending required to maintain current productive capacity.
It is NOT total CapEx (which includes growth spending).

**Method 1: Company disclosure** (best but rare)
Some companies break out maintenance vs growth CapEx in investor presentations.

**Method 2: Industry benchmarks**
| Industry | Typical Maintenance CapEx / Revenue |
|----------|-----------------------------------|
| Software/SaaS | 2-5% |
| Tech hardware | 4-7% |
| Consumer staples | 3-5% |
| Industrials | 3-6% |
| Utilities | 40-60% of total CapEx |
| Energy (upstream) | 30-50% of total CapEx |
| Telecom | 40-60% of total CapEx |
| Retail | 30-50% of total CapEx |

**Method 3: D&A as proxy**
- For asset-light businesses: Maintenance CapEx ≈ D&A (reasonable proxy)
- For asset-heavy businesses: Maintenance CapEx may exceed D&A if assets are aging
  (check average PPE age = Gross PPE / D&A; if increasing, D&A understates maintenance needs)

**Method 4: PPE ratio analysis**
```
If PPE / Revenue is stable over 5 years → Maintenance CapEx ≈ D&A
If PPE / Revenue is declining → Maintenance CapEx > D&A (underinvesting)
If PPE / Revenue is rising → Growth CapEx is significant → Maintenance < Total CapEx
```

### Owner Earnings Multiple Selection

| Company Profile | Multiple Range | Rationale |
|----------------|---------------|-----------|
| No-growth, commodity | 6-8x | No reinvestment value, cash cow |
| Slow growth (GDP-like, 2-4%) | 8-12x | Steady, predictable, low risk |
| Moderate growth (5-10%) | 12-16x | Growth adds value, proven model |
| Strong growth + quality (10-15%) | 16-20x | Moat-protected growth |
| Exceptional growth + wide moat (15%+) | 20-25x | Rare quality, use with caution |

### Owner Earnings Valuation
```
Intrinsic Value = Owner Earnings × Selected Multiple
                + Excess Cash
                - Total Debt
```
Per-share: divide by diluted shares outstanding.

---

## 3. Reverse DCF

### Purpose
Work backwards from the current market price to determine what growth rate the
market is implying. Then assess if that implied growth is realistic.

### Process

**Step 1: Determine current Enterprise Value**
```
EV = Market Cap + Total Debt + Minority Interest + Preferred Stock - Cash
```

**Step 2: Calculate base FCF**
```
Base FCF = Current Year FCF (TTM, adjusted for one-time items)
```

**Step 3: Set assumptions**
- WACC: Same as used in forward DCF (see industry-research-v2 valuation template)
- Terminal growth: 2.5% (standard)
- DCF period: 10 years
- FCF margin trajectory: assume current margins hold (or specify assumption)

**Step 4: Solve for implied revenue growth**
```
EV = Σ(t=1 to 10) [FCF_t / (1+WACC)^t] + Terminal Value / (1+WACC)^10

where FCF_t = Revenue × (1+g)^t × FCF_Margin
and Terminal Value = FCF_10 × (1+g_terminal) / (WACC - g_terminal)

Solve for: g (implied annual revenue growth rate)
```

**Step 5: Compare implied growth to reality**

| Implied Growth vs Benchmark | Interpretation |
|----------------------------|---------------|
| Implied << Historical (e.g., implied 3% vs historical 15%) | Market is very pessimistic — potential value opportunity |
| Implied ≈ Historical | Market pricing fairly based on trend continuation |
| Implied >> Historical | Market expects acceleration — high risk if it doesn't materialize |
| Implied >> Industry growth | Market expects massive market share gains — validate with moat analysis |
| Implied < 0% | Market expects decline — is this justified or overdone? |

### Reverse DCF Summary Template
| Metric | Value |
|--------|-------|
| Current Market Cap | $XX B |
| Enterprise Value | $XX B |
| Base FCF (TTM) | $XX M |
| WACC Used | XX% |
| Terminal Growth | 2.5% |
| **Implied Revenue Growth** | **XX%** |
| Historical Revenue Growth (5yr) | XX% |
| Industry Growth Rate | XX% |
| Analyst Consensus Growth | XX% |
| Our Moat-Informed Growth Estimate | XX% |
| **Market Pricing vs Our Estimate** | **Over/Under/Fair** |

---

## 4. Asset-Based Valuation

### When to Use
- Company trading near or below book value (P/B < 1.5)
- Capital-intensive businesses (utilities, real estate, manufacturing)
- Holding companies or conglomerates
- Financial companies (banks, insurance)
- Liquidation analysis

### Adjusted Net Asset Value
```
Adjusted NAV = Tangible Assets (at market value)
              + Identifiable Intangibles (conservatively valued)
              - All Liabilities
              - Contingent Liabilities
              - Preferred Stock
              - Minority Interest
```

### Asset Adjustments
| Asset | Book Value Adjustment |
|-------|----------------------|
| Cash | = Book value (no adjustment) |
| Receivables | Discount by 2-5% for collection risk |
| Inventory | Use lower of cost or market; LIFO reserve adjustment |
| Real Estate | Adjust to current appraised/market value (may be >> book) |
| PPE | Adjust for replacement cost vs depreciated book value |
| Goodwill | Typically write down to $0 for conservative NAV |
| Other Intangibles | Value only identifiable, separable intangibles (patents, licenses) |
| Investments | Mark to current market value |

### Sum-of-the-Parts (SOTP) Valuation
For conglomerates or multi-segment businesses:

| Segment | Revenue | EBITDA | Appropriate Multiple | Segment EV |
|---------|---------|--------|---------------------|-----------|
| Segment A | $XX | $XX | Xx (peer comp) | $XX |
| Segment B | $XX | $XX | Xx (peer comp) | $XX |
| **Total Segment Value** | | | | **$XX** |
| + Cash | | | | $XX |
| - Debt | | | | -$XX |
| - Holdco Discount (15-25%) | | | | -$XX |
| **SOTP Equity Value** | | | | **$XX** |

### Holdco Discount Guide
| Discount | Criteria |
|---------|---------|
| 10-15% | Transparent reporting, proven management, catalysts for simplification |
| 15-20% | Standard conglomerate, adequate reporting |
| 20-25% | Complex structure, poor segment reporting, unclear capital allocation |
| 25-35% | Governance concerns, unrelated businesses, no simplification plan |

---

## 5. Valuation Triangulation

### Method Weighting by Company Type

| Company Type | EPV | Owner Earnings | DCF | Asset-Based | Examples |
|-------------|-----|---------------|-----|-------------|----------|
| **Asset-light growth** | 15% | 25% | 45% | 0% | SaaS, marketplace, digital |
| **Asset-light mature** | 25% | 30% | 30% | 0% | Consulting, media, asset-light industrial |
| **Asset-heavy growth** | 15% | 20% | 35% | 30% | Semiconductor fab, heavy manufacturing |
| **Asset-heavy mature** | 25% | 20% | 25% | 30% | Utilities, REITs, infrastructure |
| **Cyclical** | 30% | 25% | 25% | 20% | Commodities, autos, chemicals |
| **Financial** | 10% | 10% | 20% | 60% | Banks, insurance, asset managers |
| **Holding company** | 5% | 5% | 10% | 80% (SOTP) | Conglomerates, investment holding |
| **Turnaround** | 30% | 15% | 20% | 35% | Distressed, restructuring |

### Weighted Intrinsic Value Calculation
```
Weighted IV = Σ (Method_i Value × Method_i Weight)
```

### Margin of Safety Formula
```
Margin of Safety = (Weighted Intrinsic Value - Current Market Price) / Weighted Intrinsic Value × 100%
```

### Margin of Safety Interpretation
| MoS | Classification | Action |
|-----|---------------|--------|
| > 40% | Deep value | Strong buy — significant cushion for errors |
| 30-40% | Attractive | Buy with confidence if quality grades support |
| 20-30% | Reasonable | Buy if quality is high (moat Wide, EQ/CA grades A/B) |
| 15-20% | Marginal | Consider only for highest quality businesses |
| 5-15% | Insufficient | Watchlist — wait for better entry |
| < 5% | Fair valued | No margin of safety, do not initiate position |
| Negative | Overvalued | Avoid — market price exceeds intrinsic value |

### Valuation Summary Table Template
| Method | Value/Share | Weight | Weighted Value | Key Assumption |
|--------|-----------|--------|---------------|---------------|
| EPV | $XX | XX% | $XX | Normalized margin: XX% |
| Owner Earnings | $XX | XX% | $XX | Multiple: XXx |
| DCF Base | $XX | XX% | $XX | Growth: XX%, WACC: XX% |
| DCF Bull | $XX | — | — | Growth: XX% |
| DCF Bear | $XX | — | — | Growth: XX% |
| Asset-Based | $XX | XX% | $XX | Method: [NAV/SOTP] |
| **Weighted IV** | | **100%** | **$XX** | |
| Current Price | | | $XX | |
| **Margin of Safety** | | | **XX%** | |

### Sanity Checks
Before finalizing valuation:
1. Does the intrinsic value imply a reasonable P/E? (if IV implies P/E > 40, question assumptions)
2. Is the range between methods too wide? (if max/min > 2x, re-examine outlier)
3. Does EPV > DCF? (unusual — would mean growth destroys value; investigate)
4. Are assumptions consistent across methods? (same tax rate, CapEx, etc.)
5. Does reverse DCF implied growth match your forward DCF growth assumption?

### NOTE on DCF
Do NOT duplicate the 3-scenario DCF template here.
Reference: `~/.claude/skills/industry-research-v2/references/valuation-template.md`
That file contains the complete DCF methodology including:
- WACC calculation by risk profile
- 10-year projection template
- Terminal value calculation
- Bull/Base/Bear scenario framework
- Sanity checks for DCF assumptions
