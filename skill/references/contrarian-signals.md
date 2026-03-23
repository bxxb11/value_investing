# Contrarian Signals Reference

## 1. 13F Filing Analysis Guide

### What 13F Filings Show
- Quarterly disclosure of equity holdings by institutional managers with > $100M AUM
- Filed within 45 days of quarter end (e.g., Q4 filings due by Feb 14)
- Shows: security name, shares held, market value
- Does NOT show: short positions, options, bonds, or positions < reporting threshold

### How to Interpret Changes
| Change | Signal | Confidence |
|--------|--------|-----------|
| New position by value investor | Bullish — someone did deep work | ★★☆ |
| Increased position > 25% | Conviction increasing | ★★☆ |
| Decreased position > 25% | Conviction decreasing or portfolio rebalancing | ★☆☆ |
| Full exit | Thesis broken or fully valued (in their view) | ★★☆ |
| Multiple institutions adding simultaneously | Broad institutional interest building | ★★☆ |
| Multiple institutions exiting simultaneously | Red flag — investigate why | ★★☆ |

### Notable Value Investors to Track
- Berkshire Hathaway (Buffett/Combs/Weschler)
- Baupost Group (Seth Klarman)
- Greenlight Capital (David Einhorn)
- Third Point (Dan Loeb)
- Pershing Square (Bill Ackman)
- Appaloosa Management (David Tepper)
- ValueAct Capital (activist value)
- Dodge & Cox (long-term value)
- Tweedy Browne (deep value)
- Fairholme Capital (Bruce Berkowitz)

### Web Search Strategies
- "[ticker] 13F institutional ownership"
- "[ticker] institutional holders top shareholders"
- "[ticker] hedge fund ownership changes"
- "[value investor name] portfolio Q[X] [year]"

### Institutional Ownership Interpretation
| Ownership % | Interpretation |
|-------------|---------------|
| < 30% | Under-owned — potential discovery opportunity |
| 30-60% | Normal for mid-cap |
| 60-85% | Normal for large-cap |
| > 85% | Heavily owned — crowding risk, limited marginal buyers |
| > 95% | Extremely crowded — any seller pressure magnified |

---

## 2. Short Interest Analysis

### Key Metrics
```
Short Interest Ratio = Shares Short / Total Float
Days to Cover = Shares Short / Average Daily Volume
```

### Interpretation Thresholds
| Short Interest (% of Float) | Days to Cover | Classification | Signal |
|------------------------------|--------------|---------------|--------|
| < 3% | < 2 | Very low | Bulls fully in control; no contrarian edge |
| 3-5% | 2-4 | Normal | Healthy skepticism; balanced |
| 5-10% | 4-7 | Elevated | Bears have a thesis — investigate their case |
| 10-20% | 7-14 | High | Significant bearish consensus; potential contrarian buy |
| > 20% | > 14 | Extreme | Very high bearish conviction; short squeeze potential |

### Trend Analysis (6-month window)
- **Increasing SI**: Growing bearish conviction — either bears are right or opportunity building
- **Stable SI**: Established bear thesis, no new information
- **Decreasing SI**: Bears covering — either they're wrong or thesis played out
- **Spike then decline**: Short-lived concern, probably resolved

### Short Squeeze Conditions
All three must be present:
1. Short interest > 15% of float
2. Fundamental improvement (earnings beat, new product, management change)
3. Catalyst to trigger covering (positive surprise, activist involvement)

### Web Search
- "[ticker] short interest"
- "[ticker] short interest history"
- "[ticker] days to cover short ratio"

---

## 3. Analyst Consensus Analysis

### Rating Distribution
| Metric | What to Gather | Source |
|--------|---------------|--------|
| % Buy/Overweight | Proportion of bullish ratings | "[ticker] analyst ratings" |
| % Hold/Neutral | Proportion of neutral ratings | Same search |
| % Sell/Underweight | Proportion of bearish ratings | Same search |
| Average Price Target | Consensus fair value estimate | "[ticker] price target" |
| High/Low Price Target | Range of analyst views | Same search |
| Number of Analysts | Coverage breadth | Same search |

### Interpretation
| Distribution | Signal |
|-------------|--------|
| > 80% Buy | Extreme bullish consensus — crowded, contrarian sell signal |
| 60-80% Buy | Moderate bullish — normal for good companies |
| 40-60% Buy | Mixed — balanced views, no consensus edge |
| < 40% Buy | Bearish lean — contrarian buy signal if fundamentals support |
| > 30% Sell | Rare — strong negative consensus, investigate |

### Revision Momentum
Track over 30 / 60 / 90 days:
- Count of upgrades vs downgrades
- Direction of EPS estimate changes (FY1 and FY2)
- Direction of price target changes

| Revision Pattern | Signal |
|-----------------|--------|
| Accelerating upgrades | Positive momentum — may already be priced in |
| Accelerating downgrades | Negative momentum — potential reset opportunity |
| Stable estimates | No new information in consensus |
| Estimates rising after cuts | Inflection — potentially the best contrarian signal |

### Web Search
- "[ticker] analyst ratings consensus"
- "[ticker] earnings estimates revisions"
- "[ticker] price target changes"
- "[ticker] analyst upgrades downgrades"

---

## 4. Sentiment Scoring

### Options Market
| Put/Call Ratio | Interpretation |
|---------------|---------------|
| < 0.5 | Extreme bullish — complacency risk |
| 0.5-0.7 | Bullish |
| 0.7-1.0 | Neutral |
| 1.0-1.3 | Bearish |
| > 1.3 | Extreme bearish — fear elevated |

### Implied Volatility
- Compare current IV to 52-week IV range
- High IV (> 75th percentile): Market expecting big move — sentiment is uncertain
- Low IV (< 25th percentile): Market complacent — potential for surprise

### News/Social Sentiment
Qualitative assessment from recent headlines:
- Overwhelmingly positive → caution (priced in)
- Overwhelmingly negative → opportunity (if fundamentals intact)
- Mixed/ignored → potential discovery

---

## 5. Contrarian Score Calculation

### Component Scoring (each ±1)

| Component | -1 (Bearish Consensus) | 0 (Neutral) | +1 (Bullish Consensus) |
|-----------|----------------------|-------------|----------------------|
| Short Interest | SI > 10% of float | SI 3-10% | SI < 3% |
| Analyst Consensus | < 40% Buy or majority downgrades | 40-80% Buy | > 80% Buy |
| 13F Flow | Institutions net selling / exiting | Mixed | Institutions net buying / overweight |
| Earnings Revisions | Net downward revisions | Stable | Net upward revisions |
| Options Sentiment | Put/call > 1.2 | 0.7-1.2 | Put/call < 0.7 |

### Composite Score
```
Contrarian Score = Short Interest + Analyst + 13F + Revisions + Options
```

### Interpretation
| Score | Label | Meaning |
|-------|-------|---------|
| -5 to -3 | Extreme Bearish Consensus | Strong contrarian BUY if fundamentals support |
| -2 to -1 | Moderate Bearish | Worth investigating contrarian long thesis |
| 0 | Balanced | No sentiment edge — rely on fundamentals alone |
| +1 to +2 | Moderate Bullish | Crowding risk — be cautious buying here |
| +3 to +5 | Extreme Bullish Consensus | Strong contrarian SELL signal — don't add, consider trimming |

### Critical Rule
**A contrarian signal is context, NOT a thesis.** Always subordinate to fundamental analysis.
- Contrarian buy + strong fundamentals = high-confidence opportunity
- Contrarian buy + weak fundamentals = value trap
- Contrarian sell + strong fundamentals = hold, but don't add
- Contrarian sell + weak fundamentals = sell immediately

---

## 6. "Where Consensus Might Be Wrong" Template

### Paragraph 1: What the Market is Pricing In
"Based on the current price of $[X] and our reverse DCF analysis, the market is implying
[X]% annual revenue growth and [X]% terminal margins. Analyst consensus of [X]% Buy ratings
and an average price target of $[X] suggests the market views [Company] as [overvalued/
fairly valued/undervalued]. Short interest of [X]% indicates [low/moderate/high] bearish
conviction."

### Paragraph 2: What the Market is Missing
"Our analysis suggests the market may be [overestimating/underestimating] [specific factor]:
- [Moat insight]: [Evidence from moat analysis that contradicts market view]
- [Earnings quality insight]: [What the numbers reveal that surface metrics don't]
- [Management insight]: [Capital allocation evidence the market isn't weighting]
- [Industry insight]: [Secular trend or transformation force not yet priced]"

### Paragraph 3: Our Variant Perception
"Our variant perception centers on [specific disagreement with consensus]. We believe
[Company]'s [specific advantage/disadvantage] is worth [more/less] than the market currently
assigns because [evidence]. If our thesis is correct, the stock should trade at $[intrinsic
value], representing [X]% [upside/downside] from current levels. The key catalyst to close
this gap is [specific event/trigger] expected in [timeframe]."
