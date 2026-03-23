# Kill Criteria Guide

## What Makes a Good Kill Criterion

A kill criterion is a pre-committed exit trigger that removes emotion from sell decisions.
The best kill criteria share five qualities:

### 1. Specific
Names the exact metric, event, or condition.
- BAD: "The business deteriorates"
- GOOD: "ROIC falls below WACC for 2 consecutive quarters"

### 2. Measurable
Has a quantifiable threshold that can be objectively evaluated.
- BAD: "Management loses focus"
- GOOD: "CEO sells > 25% of personal holdings outside of a 10b5-1 plan"

### 3. Time-Bound
Specifies the evaluation timeframe.
- BAD: "Revenue slows"
- GOOD: "Revenue declines > 10% YoY for 2 consecutive quarters"

### 4. Pre-Committed
Decided BEFORE the investment, not after the stock has already dropped 30%.
This is the entire point — pre-commitment defeats behavioral biases:
- Anchoring ("it used to be $150, so $100 must be cheap")
- Sunk cost ("I've already lost 30%, I can't sell now")
- Confirmation bias ("this bad quarter is just noise")

### 5. Independent
Not all criteria should be triggered by the same event. Diversify across categories
so you have multiple tripwires for different failure modes.

---

## 5 Kill Criterion Categories

### Category 1: Fundamental Deterioration
Trigger: Core business metrics breach unacceptable thresholds.

Example kill criteria:
| # | Kill Criterion | Typical Trigger Level |
|---|---------------|----------------------|
| 1 | ROIC falls below WACC | 2 consecutive quarters below WACC |
| 2 | Revenue decline acceleration | > 10% YoY decline for 2 consecutive quarters |
| 3 | Gross margin compression | > 500bps compression from entry-date level |
| 4 | Free cash flow turns negative | 2+ consecutive quarters negative FCF |
| 5 | Leverage exceeds safety threshold | Net Debt/EBITDA > 4.0x (or sector-specific limit) |
| 6 | Earnings quality deterioration | Beneish M-Score crosses above -1.78 |
| 7 | Working capital deterioration | Receivables growing > 2x revenue growth for 3 quarters |
| 8 | Dividend cut (for dividend thesis) | Any reduction in dividend |

**How to set thresholds**: Use the company's own history as a baseline. If ROIC has never
been below 15%, a threshold of 10% (WACC + spread) makes sense. If gross margins have
been 60-65% for a decade, 55% is a meaningful deterioration.

### Category 2: Moat Erosion
Trigger: Competitive advantages are measurably weakening.

Example kill criteria:
| # | Kill Criterion | Typical Trigger Level |
|---|---------------|----------------------|
| 1 | Market share decline | > 300bps loss in 12 months |
| 2 | Net Revenue Retention drops (SaaS) | NRR falls below 100% |
| 3 | Customer churn acceleration | Churn rate exceeds 2x current level |
| 4 | Key patent expiration | Core patent expires without replacement pipeline |
| 5 | Regulatory barrier removal | Regulatory change lowers entry barriers |
| 6 | Pricing power loss | Unable to pass through cost increases, ASP declining |
| 7 | Network effect weakening | User engagement metrics declining > 20% |
| 8 | New competitor gains traction | Competitor reaches > 10% market share from < 2% in 18 months |

**How to detect**: Compare moat metrics quarterly. If 2+ moat sources show deterioration
in the same quarter, escalate to full re-evaluation.

### Category 3: Management Red Flags
Trigger: Actions that suggest misalignment, incompetence, or malfeasance.

Example kill criteria:
| # | Kill Criterion | Typical Trigger Level |
|---|---------------|----------------------|
| 1 | CFO departure | Departure without announced successor within 30 days |
| 2 | CEO insider selling | Sells > 25% of holdings outside 10b5-1 plan |
| 3 | Accounting restatement | Any restatement of financial results |
| 4 | Poison pill adoption | Board adopts without shareholder vote |
| 5 | Related-party transaction | Transaction exceeding $10M (or 1% revenue) |
| 6 | Value-destroying acquisition | Acquisition at > 15x EBITDA in a < 10x EBITDA industry |
| 7 | Guidance credibility collapse | Miss own guidance by > 10% for 2 consecutive periods |
| 8 | Auditor change | Change to lesser-known auditor without clear explanation |

**Important**: Not all management changes are kill signals. Planned succession, routine
10b5-1 selling, and strategic pivots may be positive. The kill criterion should focus on
UNEXPECTED or CONCERNING actions.

### Category 4: Valuation Ceiling
Trigger: Stock has appreciated to or beyond intrinsic value — time to harvest gains.

Example kill criteria:
| # | Kill Criterion | Typical Trigger Level |
|---|---------------|----------------------|
| 1 | Margin of safety exhausted | MoS falls below 5% based on updated intrinsic value |
| 2 | P/E reaches historical ceiling | P/E > 30x or > 2x entry P/E |
| 3 | EV/EBITDA exceeds sector premium | EV/EBITDA > 150% of sector average |
| 4 | FCF yield below risk-free rate | Forward FCF yield < 10yr Treasury yield |
| 5 | Reverse DCF implies unrealistic growth | Implied growth > 2x historical growth rate |

**Note**: Valuation ceilings are SELL triggers, not just stop-loss triggers. Selling a
winner at full value is as disciplined as cutting a loser.

### Category 5: Thesis Invalidation
Trigger: A core assumption from the original investment thesis proves wrong.

Example kill criteria:
| # | Kill Criterion | Typical Trigger Level |
|---|---------------|----------------------|
| 1 | Regulatory denial | Key product/approval denied by regulator |
| 2 | Major customer loss | Customer representing > 15% revenue terminates |
| 3 | Technology disruption | Core product becomes obsolete (adoption of substitute > 20%) |
| 4 | Business model change | Merger or pivot fundamentally alters the business |
| 5 | Key assumption violation | Assumption #[X] from thesis proves wrong (be specific) |

**How to write thesis-specific criteria**: Look at each numbered assumption in the
Investment Thesis (Section 1 of the memo). For each assumption, write: "If [assumption]
proves wrong, specifically if [measurable condition], then exit."

---

## How Many Kill Criteria to Set

- **Minimum**: 3 (covering at least 3 different categories)
- **Recommended**: 4-5 (one from each category)
- **Maximum**: 7 (more than this creates decision paralysis)

### Category Distribution Guide
| Portfolio Type | Recommended Mix |
|---------------|----------------|
| Growth stocks | 1 Fundamental + 1 Moat + 1 Management + 1 Valuation + 1 Thesis |
| Value stocks | 2 Fundamental + 1 Management + 1 Valuation + 1 Thesis |
| Turnarounds | 2 Fundamental + 1 Management + 1 Thesis + 1 Custom (leverage) |
| Dividend stocks | 1 Fundamental (dividend) + 1 Fundamental (coverage) + 1 Valuation + 1 Thesis |

---

## Common Mistakes in Kill Criteria

### 1. Too Vague
- "The company doesn't perform well" → WHAT metric? WHAT threshold?
- Fix: Every criterion must have a number or specific event.

### 2. Too Many
- 10+ criteria means you'll always find a reason to sell or always find a reason to ignore
- Fix: Limit to 5-7 maximum. Prioritize the highest-impact triggers.

### 3. Too Tight
- "Sell if the stock drops 5% from purchase price" → Normal volatility, not fundamental change
- Fix: Kill criteria should reflect fundamental change, not price noise. A 20% price drop
  might be a buying opportunity, not a sell signal.

### 4. Ignoring Triggered Criteria
- "Well, it triggered but I think it's temporary" → This defeats the purpose
- Fix: Follow the process below. You CAN override, but you MUST document why.

### 5. Not Updating
- Kill criteria set at purchase should be reviewed quarterly
- Thresholds may need adjustment as the business evolves
- Fix: Quarterly review — add, remove, or adjust thresholds.

### 6. All Correlated
- All criteria tied to revenue growth → one bad quarter triggers everything
- Fix: Distribute across categories (fundamental, moat, management, valuation, thesis)

---

## Kill Criteria Template Table

| # | Category | Kill Criterion | Current Status | Trigger Level | Distance to Trigger | Action |
|---|----------|---------------|----------------|---------------|-------------------|--------|
| 1 | Fundamental | [Specific metric + condition] | [Current value] | [Threshold] | [X% or X units away] | [Exit plan] |
| 2 | Moat | [Specific metric + condition] | [Current value] | [Threshold] | [X% or X units away] | [Exit plan] |
| 3 | Management | [Specific event or metric] | [Current status] | [Trigger event] | [N/A or risk level] | [Exit plan] |
| 4 | Valuation | [Valuation metric + ceiling] | [Current value] | [Threshold] | [X% or X units away] | [Exit plan] |
| 5 | Thesis | [Assumption + falsification] | [Current status] | [Trigger condition] | [Assessment] | [Exit plan] |

**Distance to Trigger**: This is critical — it tells the reader how close the position
is to a forced exit. Green (> 50% away), Yellow (25-50% away), Red (< 25% away).

---

## Process When a Kill Criterion is Triggered

### Step 1: Verify (Day 1)
- Confirm the data is correct (not a reporting error or data feed issue)
- Check the source (official filing vs. estimate vs. media report)
- If data error → document, continue holding

### Step 2: Assess (Day 1-3)
Is the trigger temporary or structural?

**Temporary indicators**:
- One-time event (natural disaster, one-quarter inventory build)
- Company has addressed the issue with credible action
- Industry-wide, not company-specific
- Expected to reverse within 1-2 quarters

**Structural indicators**:
- Reflects a fundamental shift in competitive position
- Multiple quarters of deterioration preceding the trigger
- Company has not acknowledged or addressed the issue
- Company-specific, not industry-wide

### Step 3: Act

**If structural (default action)**:
1. Sell 50% of position immediately (within 1 week)
2. Set a 30-day deadline to sell remainder
3. Only retain remainder if new, compelling evidence emerges
4. Document the exit thesis

**If temporary (exception — must document)**:
1. Write a brief memo: WHY you believe it's temporary (specific evidence)
2. Set a tighter monitoring schedule (monthly → weekly)
3. Set a harder deadline: "If not reversed by [date], exit remaining position"
4. Reduce position by 25% as a risk reduction measure
5. File the exception memo with the investment record

### Step 4: Record
- Document what happened, what you decided, and why
- Update the kill criteria table with the outcome
- Use this as a learning input for future investments

---

## Quarterly Review Process

Every quarter, review all active kill criteria:

1. **Update Current Status**: Refresh all metric values
2. **Assess Distance to Trigger**: Is the position getting closer or further from triggers?
3. **Adjust if Needed**:
   - Tighten thresholds if risk has increased
   - Loosen thresholds only if the business has meaningfully strengthened (rare)
   - Add new criteria if new risks have emerged
   - Remove criteria if the risk they addressed no longer exists
4. **Document Changes**: Record any adjustments and rationale
