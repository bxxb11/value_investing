# Known Limitations & Long-Term Risk Register

**Reference:** PRD v1.5 §5 (updated for PRD v1.6.1 slimming) • **Last Updated:** 2026-12-20 • **Scope:** `src/investment_agent/`, `config/`, `skill/`, `.github/workflows/`

This register documents known system-level architectural limitations, data-source ceilings, and operational friction identified during the 2026-12-13 Code Audit and PRD v1.5 design review. Each entry records the **short-term mitigation** (PR-1 through PR-5), the **residual risk** that cannot be eliminated without changing core constraints, and the **explicit trigger condition** for a future upgrade.

---

| ID | Limitation / Risk | Short-Term Mitigation (PR-1 – PR-5) | Residual Risk | Future Upgrade Trigger |
| :--- | :--- | :--- | :--- | :--- |
| **SYS-01** | **Engineering Maintenance Tax Inversion** (`#工程维护税倒挂`) | Cut high-maintenance RFC YAML-patching CLI commands (`propose` / `apply` / `rollback-amendment`), full-market Python `discovery/` screener, and `topics/queue.yaml` state machine; stabilize core engine fixes then enter low-frequency maintenance mode. | Dual-drive builder mindset can still tempt ad-hoc feature bloat over time. | If tool maintenance exceeds investment research time for **2 consecutive weeks**, freeze all new feature development for **1 month**. |
| **SYS-02** | **AI Briefing Capability Illusion & 90-Day Price-Race Noise** (`#AI能力幻觉`) | Retire the 90-day pure-price paper-race gate; adopt a 2-earnings-quarter thesis validation funnel and add a mandatory **Feynman Check** in Pre-Trade Challenge (explain business model & 3 kill criteria in user's own words). | Conviction under a severe real-money drawdown cannot be fully proven on paper. | Whenever any satellite equity experiences its **first ≥ 20% drawdown**, require a decision-log review for emotional/thesis drift. |
| **SYS-03** *(incl. Code Audit #2)* | **Free Data-Source Ceiling** (`#免费数据源天花板`: FMP free tier returns only `limit=5` annual P/E points → 20%/step jumps; current top-10 ETF weights back-projected 5Y introduce survivorship/look-ahead bias; cross-sector XBRL normalization gaps) | Display nominal `ERP (^TNX)`, real `ECY (DFII10)`, and 5Y dividend-yield percentiles side-by-side for cross-validation; focus P2 automated vigil on SEC EDGAR filing freshness & hard red flags rather than fragile cross-sector scoring. | Still lacks 10Y quarterly/monthly P/E history, true historical ETF constituent weights, and standardized cross-sector factor data. | Re-evaluate paid market/fundamental data feeds once combined investable NLV exceeds **$200K–$300K**, or active satellite equities reach **≥ 3** and are demonstrably constrained by data granularity. |
| **SYS-04** | **10% Satellite Leverage Miscalculation & Discipline Drift** (`#目标缺口错算`) | Add deterministic `goal_tracker` (`invest-agent simulate-goal`) monthly 3-lever sensitivity table (savings rate, horizon, core compounding); allow low-cost broad sector ETFs to absorb satellite sleeve exposure. | Combined retirement baseline remains uncalibrated until Fidelity (Taxable + Roth IRA) and external retirement balances are fully imported. | After importing full Fidelity account balances, re-run `simulate-goal` to calibrate savings rate, retirement horizon, or target allocation. |
| **SYS-05** | **15-Year Operational Friction** (`#15年生活摩擦`: read-only CI + local CLI + manual Fidelity CSV export) | Relax Fidelity CSV calibration cadence to monthly (aligned with DCA day); auto-downgrade daily briefing to observation-only mode when snapshots are > 30 days stale; add GitHub Actions `workflow_dispatch` lightweight decision/override logging. | Fidelity has no official personal API or MCP server; monthly manual CSV export remains an irreducible friction point. | If Fidelity introduces an official read-only personal API or compliant connector, immediately replace the CSV ingestion layer. |

---

## Code Audit #2 Detail: FMP 5Y P/E Sample Size & Survivorship Bias

- **Location:** `src/investment_agent/data_sources/diagnostics_provider.py` (`limit=5` annual FMP ratios + current top-10 ETF constituent weights used to synthesize 5Y historical P/E).
- **Impact:**
  1. Only 5 annual observations create coarse **20% percentile buckets** (a minor price tick can jump a holding between `Fair` at 60% and `Overvalued` at 80%).
  2. Back-projecting today's top-10 ETF weights over 5 years systematically overweights recent mega-cap winners relative to their historical weights.
- **Operational Rule:** Do not make large allocation shifts solely from 5-point P/E percentile crossings; cross-check **nominal ERP (`^TNX`)**, **real ECY (`DFII10`)**, and **5Y dividend yield percentile** in the diagnostics report.
