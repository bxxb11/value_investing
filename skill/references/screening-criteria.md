# Screening Criteria Reference

## Pre-Built Screens

### Screen 1: Value + Quality (Default)

The balanced screen for finding high-quality businesses at reasonable valuations.

| Filter | Criteria | Rationale |
|--------|----------|-----------|
| Market Cap | > $1B | Liquidity, analyst coverage |
| P/E (TTM) | < 20 OR below own 5yr avg | Relative cheapness |
| P/FCF | < 18 | Cash-based cheapness |
| ROIC (TTM) | > 12% | Quality threshold (above typical WACC) |
| Net Debt/EBITDA | < 3.0x | Balance sheet safety |
| FCF Yield | > 4% | Cash return potential |
| Revenue Growth (3yr CAGR) | > 5% | Not in secular decline |

Best for: Core value investing — businesses that earn good returns and trade at fair prices.

### Screen 2: Deep Value

Graham-style quantitative value. Fishing in the cheapest decile.

| Filter | Criteria | Rationale |
|--------|----------|-----------|
| Market Cap | > $500M | Avoid illiquid micro-caps |
| P/B | < 1.0 | Trading below book value |
| P/E (TTM) | < 12 | Deeply cheap on earnings |
| Dividend Yield | > 3% | Income + valuation signal |
| Current Ratio | > 1.5 | Short-term solvency |
| Net Debt/Equity | < 0.5 | Conservative balance sheet |

Best for: Cigar-butt investing, special situations, cyclical troughs.
Risk: Many deep value stocks are cheap for a reason — pair with earnings quality analysis.

### Screen 3: Quality Compounder

Buffett-style: wonderful businesses at fair prices.

| Filter | Criteria | Rationale |
|--------|----------|-----------|
| Market Cap | > $5B | Established businesses |
| ROIC (TTM) | > 20% | Exceptional capital efficiency |
| Revenue Growth (3yr CAGR) | > 10% | Growing demand |
| Gross Margin | > 40% | Pricing power signal |
| P/E (TTM) | < 25 | Not excessively priced |
| FCF Margin | > 15% | Strong cash conversion |
| Net Debt/EBITDA | < 2.0x | Conservative leverage |

Best for: Long-term compounders with durable moats. Willing to pay moderate prices for quality.
Note: This screen produces fewer results — quality compounders rarely trade cheaply.

### Screen 4: Turnaround

Contrarian plays on companies experiencing temporary distress.

| Filter | Criteria | Rationale |
|--------|----------|-----------|
| Market Cap | > $1B | Avoid uninvestable situations |
| Price vs 52wk High | < -40% | Significant drawdown |
| Net Insider Buying | Positive last 6 months | Insiders see value |
| Operating Margin (QoQ) | Improving for 2+ quarters | Turnaround underway |
| Debt/Equity | < 1.5 | Survivable leverage |
| Cash / Market Cap | > 10% | Runway to execute turnaround |

Best for: Experienced investors comfortable with higher risk. Requires deep fundamental work.
Risk: Falling knives, value traps. ALWAYS run earnings quality analysis (Step 3) on turnarounds.

### Screen 5: Dividend Growth

Compounding through growing income streams.

| Filter | Criteria | Rationale |
|--------|----------|-----------|
| Market Cap | > $2B | Stability |
| Dividend Growth (5yr CAGR) | > 7% | Growing payout |
| Payout Ratio | < 60% | Room to grow dividend |
| FCF / Dividend | > 1.5x | Cash flow coverage |
| Consecutive Dividend Increases | 10+ years | Track record of commitment |
| Net Debt/EBITDA | < 3.0x | Can sustain payout |
| ROIC | > 10% | Earning above cost of capital |

Best for: Income-oriented investors seeking growing cash flows. Dividend aristocrats.

---

## Custom Screen Builder

### Available Filter Categories

**Valuation Filters**:
- P/E (TTM, Forward), P/B, P/S, P/FCF
- EV/EBITDA, EV/Revenue, EV/FCF
- FCF Yield, Earnings Yield, Dividend Yield
- PEG Ratio

**Quality Filters**:
- ROIC, ROE, ROA
- Gross Margin, Operating Margin, Net Margin, FCF Margin
- Revenue Growth (1yr, 3yr, 5yr CAGR)
- Earnings Growth (1yr, 3yr, 5yr CAGR)

**Balance Sheet Filters**:
- Net Debt/EBITDA, Debt/Equity, Net Debt/Equity
- Current Ratio, Quick Ratio
- Interest Coverage (EBIT/Interest Expense)
- Cash as % of Market Cap

**Momentum / Technical Filters**:
- Price vs 52-week High/Low
- 6-month price return
- Relative Strength (vs S&P 500)

**Insider / Institutional Filters**:
- Net Insider Buying/Selling (3mo, 6mo, 12mo)
- Institutional Ownership %
- Short Interest (% of float)

### Combining Filters
- Start with 2-3 "must have" filters (non-negotiable)
- Add 2-3 "nice to have" filters (preferred but flexible)
- Test screen: if < 5 results, loosen nice-to-haves; if > 30, tighten must-haves
- Target: 10-20 candidates for initial review

---

## Sector-Specific Adjustments

Not all sectors should be screened with the same metrics:

| Sector | Use Instead of P/E | Use Instead of P/B | Key Sector Metric |
|--------|-------------------|-------------------|------------------|
| Financials (Banks) | P/E is OK | P/TBV (tangible book) | NIM, Efficiency Ratio, NPL Ratio |
| REITs | P/FFO or P/AFFO | P/NAV | FFO Yield, Occupancy, Same-Store NOI Growth |
| Utilities | P/E is OK | P/B is OK | Dividend Yield, Rate Base Growth, Regulatory ROE |
| Biotech (pre-revenue) | EV/Pipeline Value | N/A | Cash Runway, Pipeline Phase, Probability-Adjusted NPV |
| Commodities/Mining | P/E (normalize for cycle) | P/NAV | EV/EBITDA (cyclically adjusted), Reserve Life, Cost Curve Position |
| Tech/SaaS | EV/Revenue, Rule of 40 | N/A | NRR, ARR Growth, LTV/CAC, FCF Margin |
| Insurance | P/E is OK | P/Book | Combined Ratio, Float Growth, Investment Yield |

---

## Web Search Strategies for Screening Data

### Primary Search Queries
- "stock screener [screen name] results [current year]"
- "undervalued stocks high ROIC low PE [current year]"
- "best value stocks [current year] [sector]"
- "[specific criteria] stock screener" (e.g., "P/B below 1 ROIC above 15 screener")

### Data Verification
Always cross-reference screening results with at least one additional source.
Financial data can vary between providers due to:
- Different fiscal year end handling
- TTM vs annual calculations
- Adjusted vs unadjusted earnings
- Different share count (basic vs diluted)

### Screening Limitations
- Screens find candidates, not investments — every candidate needs deep fundamental analysis
- Backward-looking: all metrics reflect the past, not the future
- Data quality: screening data may be stale (especially for small caps)
- Survivorship bias: screens don't show companies that went bankrupt
- Missing context: a low P/E might reflect genuine problems, not opportunity

---

## Screening Output Table Template

| # | Ticker | Company | Mkt Cap ($B) | P/E | P/FCF | ROIC | Net Debt/EBITDA | FCF Yield | Rev Growth 3yr | Why Interesting |
|---|--------|---------|-------------|-----|-------|------|----------------|-----------|---------------|----------------|
| 1 | | | | | | | | | | |
| 2 | | | | | | | | | | |
| ... | | | | | | | | | | |

**"Why Interesting" column**: 1 sentence on what makes this candidate stand out from
the screen. This helps prioritize which candidates to deep-dive first.

### Prioritization for Deep Dive
After screening, rank candidates by:
1. Highest margin of safety signal (cheapest on multiple metrics)
2. Highest quality signal (best ROIC, margins, growth)
3. Contrarian signal (most hated/ignored + strong fundamentals)
4. Catalyst proximity (upcoming event that could unlock value)

Select top 3-5 for full value investing analysis (Steps 2-8).
