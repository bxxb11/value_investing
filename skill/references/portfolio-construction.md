# Portfolio Construction Reference

## 1. Half-Kelly Position Sizing

### Full Kelly Formula
```
f* = (p × b - q) / b
```
Where:
- f* = fraction of portfolio to invest
- p = probability of thesis being correct
- b = ratio of profit if right to loss if wrong (gain/loss ratio)
- q = 1 - p (probability of being wrong)

### Half-Kelly (Recommended)
```
Position Size = f* / 2
```
Half-Kelly is recommended because:
- Full Kelly maximizes geometric growth but has high volatility
- Estimation errors in p and b can be catastrophic at full Kelly
- Half-Kelly captures ~75% of the growth with ~50% of the variance

### Estimating Probability (p) from Conviction Level

| Conviction | Conditions | p Range |
|-----------|-----------|---------|
| **High** | Wide moat + EQ Grade A/B + CA Grade A/B + MoS > 30% | 0.65 - 0.75 |
| **Moderate** | Narrow+ moat + EQ Grade B/C + CA Grade B/C + MoS 15-30% | 0.55 - 0.65 |
| **Low** | Any weakness in moat/EQ/CA + MoS < 15% | 0.45 - 0.55 |

### Estimating Gain/Loss Ratio (b) from Valuation

```
b = Expected Upside / Expected Downside
  = (Intrinsic Value - Current Price) / (Current Price - Bear Case Value)
```

Example:
- Intrinsic Value: $150
- Current Price: $100
- Bear Case: $70
- b = ($150 - $100) / ($100 - $70) = $50 / $30 = 1.67

### Worked Example

Company XYZ:
- Conviction: High → p = 0.70
- Intrinsic Value: $150, Current: $100, Bear Case: $70
- b = 1.67
- q = 1 - 0.70 = 0.30

```
Full Kelly: f* = (0.70 × 1.67 - 0.30) / 1.67 = (1.169 - 0.30) / 1.67 = 0.52 (52%)
Half-Kelly: f*/2 = 0.26 (26%)
```

But 26% exceeds our concentration limit (10% max for high conviction), so:
```
Final Position Size = min(Half-Kelly, Concentration Limit) = min(26%, 10%) = 10%
```

---

## 2. Concentration Limits

### Maximum Single Position
| Conviction Level | Max Position | Rationale |
|-----------------|-------------|-----------|
| High | 10% | Sufficient for meaningful impact, limited blow-up risk |
| Moderate | 5% | Balanced exposure |
| Low | 2% | Starter position, room to add on confirmation |

### Portfolio-Level Constraints
| Constraint | Limit | Rationale |
|-----------|-------|-----------|
| Single position max | 10% | No single stock can impair portfolio > 10% |
| Top 5 positions | ≤ 40% | Concentration in best ideas but diversified |
| Single sector max | 30% | Avoid sector-specific macro risk |
| Correlated group max | 25% | Stocks with similar factor exposure |
| Cash reserve minimum | 10-20% | Dry powder for opportunities |
| Total positions | 10-20 | Concentrated enough for edge, diversified enough for risk |

### Position Size Decision Matrix
| Margin of Safety | Moat Width | Quality Grades | Recommended Size |
|-----------------|------------|---------------|-----------------|
| > 40% | Wide | A/B | 8-10% (max conviction) |
| 30-40% | Wide/Narrow | A/B | 5-8% |
| 20-30% | Narrow+ | B/C | 3-5% |
| 15-20% | Any | B/C | 2-3% |
| < 15% | Any | Any | Watchlist (0%) or 1% starter |

---

## 3. Correlation Analysis Framework

Before adding a new position, check for overlap across these dimensions:

### Sector Overlap
| Current Sector Exposure | Action |
|------------------------|--------|
| < 15% in same sector | Proceed normally |
| 15-25% in same sector | Reduce position size by 25% |
| 25-30% in same sector | Reduce position size by 50% |
| > 30% in same sector | Do not add unless replacing existing position |

### Factor Exposure Overlap
Check if the new position duplicates existing factor tilts:
- **Value**: All holdings already deep value? Adding more increases value concentration
- **Quality**: All holdings high-ROIC? You're exposed to quality factor reversal
- **Size**: All small-cap? Liquidity risk is correlated
- **Momentum**: All recent outperformers? Mean-reversion risk

### Revenue Source Overlap
| Overlap Type | Risk | Action |
|-------------|------|--------|
| Same end market (e.g., 2 ad-tech stocks) | High correlation in downturn | Limit to 1-2 per end market |
| Same geography (e.g., all US domestic) | FX and macro risk concentrated | Diversify geography if possible |
| Same customer (e.g., both sell to Apple) | Customer concentration risk | Flag as correlated |

### Macro Sensitivity
| Factor | Check |
|--------|-------|
| Interest rates | How many holdings are rate-sensitive (banks, REITs, utilities)? |
| Commodity prices | How many are commodity-linked? |
| USD strength | How many have significant FX exposure? |
| Consumer spending | How many depend on discretionary spending? |
| Recession | How many are cyclical vs defensive? |

### Qualitative Correlation Assessment
For each new position, answer:
1. In a recession, would this stock AND my existing holdings all decline?
2. Does this stock share the same 2-3 key risks as an existing holding?
3. Would the same macro event (rate hike, regulation, tech disruption) hurt both?

If YES to 2+ questions → the stocks are correlated → reduce position size.

---

## 4. Entry Strategy Options

### Strategy 1: Full Position
**When**: MoS > 40% AND catalyst within 6 months AND high conviction
- Buy full target allocation immediately
- Rationale: Opportunity cost of waiting exceeds risk of further decline
- Risk: May catch falling knife if timing is early

### Strategy 2: Scale-In (1/3 - 1/3 - 1/3)
**When**: MoS 20-40% OR uncertain timing
- Buy 1/3 of target at current price
- Buy next 1/3 on 5-10% decline (if thesis intact)
- Buy final 1/3 on another 5-10% decline or on positive catalyst
- Set limit orders in advance
- Rationale: Reduces timing risk while building position

### Strategy 3: Limit Order Ladder
**When**: MoS < 20% but thesis is sound — want better entry
- Set buy orders at:
  - 5% below current price (small position)
  - 10% below current price (add more)
  - 15% below current price (full target allocation)
- Review monthly — cancel if thesis changes
- Rationale: Patient accumulation at better prices

### Strategy 4: Watchlist Only
**When**: Strong business but no margin of safety yet
- Do not buy — add to watchlist
- Set price alerts at target entry levels
- Re-run valuation quarterly
- Buy on: market correction, earnings miss that doesn't impair thesis, sector rotation

### Entry Strategy Decision Matrix
| MoS | Conviction | Catalyst Timing | Strategy |
|-----|-----------|----------------|----------|
| > 40% | High | < 6 months | Full position |
| 30-40% | High | 6-12 months | Scale-in |
| 20-30% | Moderate | Any | Scale-in |
| 15-20% | Any | Any | Limit order ladder |
| < 15% | Any | Any | Watchlist |

---

## 5. Portfolio-Level Risk Metrics

### Weighted Average Margin of Safety
```
Portfolio MoS = Σ (Position Weight_i × MoS_i)
```
Target: > 20% weighted average MoS for the total portfolio.

### Portfolio Quality Score
```
Portfolio Quality = Σ (Position Weight_i × Company Score_i)
```
Where Company Score = average of Moat (1-5), EQ Grade (A=5...F=1), CA Grade (A=5...F=1).
Target: > 3.5 weighted average.

### Upside/Downside Capture
```
Portfolio Bull Case = Σ (Weight_i × Bull Case Return_i)
Portfolio Bear Case = Σ (Weight_i × Bear Case Return_i)
Upside/Downside Ratio = Portfolio Bull Case / |Portfolio Bear Case|
```
Target: Upside/Downside > 2.0x (twice as much upside as downside).

### Sector Concentration (Herfindahl Index)
```
HHI = Σ (Sector Weight_i)²
```
- HHI < 0.15: Well diversified
- HHI 0.15-0.25: Moderately concentrated
- HHI > 0.25: Concentrated — ensure it's intentional

### Cash Position Assessment
| Cash % | Interpretation |
|--------|---------------|
| < 5% | Fully invested — no dry powder for opportunities |
| 5-10% | Light cash — adequate for small additions |
| 10-20% | Healthy cash — ready for opportunities |
| 20-30% | Elevated cash — signaling lack of opportunities at current valuations |
| > 30% | Very high cash — either extremely disciplined or paralyzed by indecision |
