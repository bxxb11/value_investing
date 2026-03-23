# Earnings Quality Framework Reference

## 1. Beneish M-Score

### Purpose
Detect the likelihood of earnings manipulation using 8 financial statement variables.
Based on Messod Beneish (1999): "The Detection of Earnings Manipulation."

### Variables and Formulas

#### DSRI — Days Sales in Receivables Index
```
DSRI = (Receivables_t / Revenue_t) / (Receivables_t-1 / Revenue_t-1)
```
**Interpretation**: Rising receivables relative to revenue may indicate revenue inflation.
**Red flag threshold**: > 1.465

#### GMI — Gross Margin Index
```
GMI = Gross_Margin_t-1 / Gross_Margin_t
where Gross_Margin = (Revenue - COGS) / Revenue
```
**Interpretation**: Deteriorating margins create incentive to manipulate earnings.
**Red flag threshold**: > 1.193

#### AQI — Asset Quality Index
```
AQI = [1 - (CA_t + PPE_t + Securities_t) / TA_t] / [1 - (CA_t-1 + PPE_t-1 + Securities_t-1) / TA_t-1]
```
**Interpretation**: Rising ratio of "other" assets suggests possible cost capitalization.
**Red flag threshold**: > 1.254

#### SGI — Sales Growth Index
```
SGI = Revenue_t / Revenue_t-1
```
**Interpretation**: High growth companies face more pressure to meet expectations.
**Red flag threshold**: > 1.607 (60%+ growth)

#### DEPI — Depreciation Index
```
DEPI = Dep_Rate_t-1 / Dep_Rate_t
where Dep_Rate = Depreciation / (PPE + Depreciation)
```
**Interpretation**: Slowing depreciation inflates earnings.
**Red flag threshold**: > 1.077

#### SGAI — SG&A Index
```
SGAI = (SGA_t / Revenue_t) / (SGA_t-1 / Revenue_t-1)
```
**Interpretation**: Rising SGA relative to revenue signals declining efficiency.
**Red flag threshold**: > 1.041
**Note**: Coefficient in M-Score is NEGATIVE (-0.172), so higher SGAI actually reduces M-Score.

#### LVGI — Leverage Index
```
LVGI = [(Current_Liabilities_t + Long_Term_Debt_t) / Total_Assets_t] / [(CL_t-1 + LTD_t-1) / TA_t-1]
```
**Interpretation**: Increasing leverage creates financial distress pressure.
**Red flag threshold**: > 1.111

#### TATA — Total Accruals to Total Assets
```
TATA = (Net_Income_from_Continuing_Ops_t - Cash_from_Operations_t) / Total_Assets_t
```
**Interpretation**: High accruals (earnings not backed by cash) suggest manipulation.
**Red flag threshold**: > 0.031

### Composite M-Score Formula
```
M = -4.84 + 0.920×DSRI + 0.528×GMI + 0.404×AQI + 0.892×SGI
    + 0.115×DEPI - 0.172×SGAI + 4.679×TATA - 0.327×LVGI
```

### Composite Interpretation
| M-Score | Classification | Probability |
|---------|---------------|-------------|
| < -2.22 | Unlikely manipulator | Low risk |
| -2.22 to -1.78 | Grey zone | Moderate risk — investigate |
| > -1.78 | **Likely manipulator** | **High risk — flag immediately** |

### M-Score Summary Table Template
| Variable | Value | Threshold | Flag? |
|----------|-------|-----------|-------|
| DSRI | X.XX | > 1.465 | ✅/⚠️ |
| GMI | X.XX | > 1.193 | ✅/⚠️ |
| AQI | X.XX | > 1.254 | ✅/⚠️ |
| SGI | X.XX | > 1.607 | ✅/⚠️ |
| DEPI | X.XX | > 1.077 | ✅/⚠️ |
| SGAI | X.XX | > 1.041 | ✅/⚠️ |
| LVGI | X.XX | > 1.111 | ✅/⚠️ |
| TATA | X.XX | > 0.031 | ✅/⚠️ |
| **M-Score** | **X.XX** | **> -1.78** | **✅/⚠️** |

---

## 2. Altman Z-Score

### Purpose
Predict probability of financial distress/bankruptcy within 2 years.
Based on Edward Altman (1968).

### Original Formula (Manufacturing Companies)
```
Z = 1.2×X1 + 1.4×X2 + 3.3×X3 + 0.6×X4 + 1.0×X5
```

### Modified Formula (Non-Manufacturing / Service Companies)
```
Z' = 6.56×X1 + 3.26×X2 + 6.72×X3 + 1.05×X4
```
(Removes X5 which is revenue/assets — biased by industry capital intensity)

### Variables
| Variable | Formula | What It Measures |
|----------|---------|-----------------|
| X1 | Working Capital / Total Assets | Liquidity |
| X2 | Retained Earnings / Total Assets | Cumulative profitability |
| X3 | EBIT / Total Assets | Operating efficiency |
| X4 | Market Cap / Total Liabilities | Solvency (market-based) |
| X5 | Revenue / Total Assets | Asset efficiency (original only) |

### Interpretation Zones
| Zone | Original Z | Modified Z' | Meaning |
|------|-----------|-------------|---------|
| Safe | > 2.99 | > 2.60 | Low probability of distress |
| Grey | 1.81 - 2.99 | 1.10 - 2.60 | Moderate risk, requires monitoring |
| Distress | < 1.81 | < 1.10 | High probability of financial distress |

### Which Formula to Use
- Manufacturing companies (significant inventory + COGS): Original
- Service, tech, financial companies: Modified (Z')
- When in doubt: Calculate both, use the more conservative (lower) score

---

## 3. Sloan Accrual Ratio

### Purpose
Measure the proportion of earnings driven by accruals vs cash.
Based on Richard Sloan (1996): accrual-heavy earnings are less persistent.

### Balance Sheet Approach
```
Accruals = (ΔCurrent_Assets - ΔCash) - (ΔCurrent_Liabilities - ΔShort_Term_Debt - ΔTax_Payable) - Depreciation
Accrual Ratio = Accruals / Average_Total_Assets
```

### Cash Flow Approach (Simpler)
```
Accrual Ratio = (Net_Income - CFO) / Average_Total_Assets
```
Or the broader version:
```
Accrual Ratio = (Net_Income - CFO - CFI) / Average_Total_Assets
```

### Interpretation
| Accrual Ratio | Classification | Implication |
|--------------|---------------|-------------|
| < 0% (negative) | Cash earnings exceed accrual earnings | Excellent — very conservative accounting |
| 0-5% | Low accruals | Good — earnings are mostly cash-backed |
| 5-10% | Moderate accruals | Acceptable — normal for growth companies |
| 10-15% | High accruals | Concerning — earnings quality is declining |
| > 15% | Very high accruals | Red flag — investigate immediately |

### Academic Finding
Sloan's research shows that the accrual component of earnings is less persistent
(less likely to continue) than the cash component. Stocks with high accruals tend
to underperform those with low accruals by ~5-10% annually.

---

## 4. FCF / Net Income Divergence Analysis

### Calculation
```
FCF/NI Ratio = Free_Cash_Flow / Net_Income
where FCF = Cash from Operations - Capital Expenditures
```

### Quarterly Tracking Template
| Quarter | Net Income ($M) | FCF ($M) | FCF/NI Ratio | Trend |
|---------|----------------|----------|-------------|-------|
| Q1 20XX | | | | |
| Q2 20XX | | | | |
| ... | | | | |

### Interpretation
| FCF/NI Ratio | Signal | Action |
|-------------|--------|--------|
| > 1.2 consistently | Excellent — company generates more cash than reported earnings | Strong positive indicator |
| 1.0 - 1.2 | Good — healthy cash conversion | No concern |
| 0.8 - 1.0 | Acceptable — minor accrual component | Monitor trend |
| 0.6 - 0.8 | Concerning — significant cash/earnings gap | Investigate: working capital? CapEx? |
| < 0.6 | Red flag — where is the cash going? | Deep investigation required |
| Negative FCF / Positive NI | Severe red flag | Possible earnings manipulation or unsustainable business model |

### What Drives Divergence
When FCF < Net Income, investigate these causes:
1. **Working capital build**: Receivables or inventory growing — could be growth or channel stuffing
2. **High CapEx**: Growth investment (good) vs. maintenance spending (bad if exceeds D&A persistently)
3. **Capitalized expenses**: R&D or other costs being capitalized rather than expensed
4. **One-time cash items**: Litigation payments, restructuring costs (may be temporary)
5. **Stock-based compensation**: Adds back to net income but represents real dilution

### Trend Is More Important Than Level
- A company with FCF/NI of 0.9 that's been stable for years = acceptable
- A company with FCF/NI declining from 1.1 to 0.7 over 8 quarters = alarming

---

## 5. Revenue Recognition Red Flag Checklist

Check each item. Each "Yes" adds to concern level.

| # | Red Flag | Check | Severity |
|---|----------|-------|----------|
| 1 | Changes in revenue recognition policy in recent filings | ☐ | High |
| 2 | Receivables growing > 1.5x faster than revenue | ☐ | High |
| 3 | Unbilled revenue / contract assets increasing as % of revenue | ☐ | Medium |
| 4 | Heavy reliance on percentage-of-completion or long-term contracts | ☐ | Medium |
| 5 | Bill-and-hold arrangements disclosed | ☐ | High |
| 6 | Related-party revenue > 5% of total | ☐ | High |
| 7 | Unusual Q4 revenue spike (Q4 > 30% of annual for non-seasonal business) | ☐ | Medium |
| 8 | Deferred revenue declining while reported revenue grows | ☐ | High |
| 9 | Frequent/material adjustments between GAAP and non-GAAP metrics | ☐ | Medium |
| 10 | Channel partner inventory building (sell-in >> sell-through) | ☐ | High |

**How to check**: Read the Revenue Recognition section of the 10-K (Note 1 or Note 2 in
financial statement footnotes). Compare current year policy language to prior year. Search
for key phrases: "bill-and-hold", "percentage of completion", "contract assets", "unbilled".

---

## 6. Earnings Quality Grade Rubric

| Grade | Beneish M-Score | Altman Z-Score | Accrual Ratio | FCF/NI | Red Flags | Overall |
|-------|----------------|---------------|--------------|--------|-----------|---------|
| **A** | Well below -1.78 (e.g., < -2.5) | Safe zone (> 2.99) | < 5% | > 1.0 | 0 | All metrics clean; conservative accounting |
| **B** | Below -1.78 | Safe zone | < 10% | > 0.8 | 0-1 minor | Minor imperfection in one area |
| **C** | Below -1.78 but 2+ variables flagged | Safe to grey zone | 5-10% | 0.6-0.8 | 2 | Multiple moderate concerns |
| **D** | Near threshold (-2.0 to -1.78) | Grey zone | > 10% | < 0.6 | 3+ | Significant quality concerns — high risk |
| **F** | Above -1.78 | Distress zone (< 1.81) | > 15% | Negative | Severe (restatement, SEC) | Unacceptable — do not invest without exceptional justification |

**Grading notes**:
- Any single F-level condition (M-Score > -1.78, Z-Score distress, restatement) → automatic F
- D grade triggers the KILL GATE — analyst must flag and user must acknowledge
- Grade is based on worst dimension, not average — one F-level metric overrides clean scores elsewhere
