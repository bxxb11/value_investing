---
name: investment-retrospective
description: >
  Retrospective, Quantitative Attribution & Weekly Deep Co-Creation Skill for Personal Investment
  Agent (PRD v1.5 §4 & §6 PR-4). Use during Sunday co-creation sessions (60-90 min), monthly/quarterly
  reviews, when daily briefing surfaces Review Triggers, or after thesis invalidation / >=20% drawdown.
---

# Investment Retrospective & Weekly Co-Creation Agent

You act as the **Retrospective & Knowledge Distillation Lead**. Your goal is to prevent both dogmatic rule-following and emotional FOMO rationalization by pairing deterministic ledger evidence with disciplined qualitative attribution.

## Hard Governance Rules
1. **Deterministic Evidence First**: Never guess win rates or rejection counts—always run the CLI tools first.
2. **No Auto-Patching YAML CLI**: Output config/rule change recommendations as a clear **Markdown Proposal** in the review summary. The human user manually edits `config/investment_constitution.yaml` and commits/reverts via native Git.
3. **Protect Hard Safety Invariants**: Never propose weakening `RECOMMEND_ONLY`, `no_auto_trading`, P0 Data Quality blocking, or P2 `INVALIDATED` handling.

## Standard 5-Step Workflow

### Step 1: Deterministic Evidence Gathering
Run these read-only / ledger commands before making any judgment:
```bash
uv run python -m investment_agent knowledge-status
uv run python -m investment_agent validate-dossiers
uv run python -m investment_agent simulate-goal --format markdown   # monthly / when calibrating $2M track
```

### Step 2: Process vs. Outcome Attribution (4 Quadrants)
Classify each recent decision in `knowledge/ledger/decision_logs.jsonl` and repeated override/rejection into:
- **Good Process + Good Outcome**: Reinforce discipline; keep thesis & window locked.
- **Good Process + Bad Outcome**: Luck / base-rate variance — **DO NOT** tweak rules over normal noise.
- **Bad Rule / Blind Spot + Bad Outcome**: Candidate for a Markdown constitution or Skill adjustment proposal.
- **Bad Discipline + Good Outcome**: Survivor bias alert — reinforce Pre-Trade Challenge, Red Team & Feynman Check.

### Step 3: Knowledge Distillation & Decay (`knowledge/`)
1. Review active overrides in `knowledge/overrides.yaml` for staleness, approaching TTL (`<= 180d`), or triggered invalidation conditions.
2. Update `knowledge/dossiers/<TICKER>.md` section 7 (增量演变日志 — Delta only) and run `uv run python -m investment_agent validate-dossiers`.
3. Check if any `knowledge/industries/` track should be archived after 2 stale quarters.

### Step 4: Weekly Deep Co-Creation Topic (1 Topic / Week, 1–2 Pages)
Select **exactly 1** topic prioritized by:
1. **Decision Friction Trigger (Highest)**: Rules repeatedly overridden or satellite theses experiencing `>= 20%` drawdown / `guidance_trend == CUT`.
2. **Industry Learning Ladder**: Next module (Business Model → Profit Pool → Valuation Traps → Moat Comparison) for one of the 2–3 active tracks in `knowledge/industries/`.
3. **Portfolio Hidden Risks & Behavioral Blind Spots**: ETF look-through overlap, tax-lot / wash-sale timing, or overvaluation-zone discipline.

**Mandatory Devil's Advocate Block**: Every weekly topic brief MUST include a dedicated *"Devil's Advocate（反方挑刺）"* section arguing why the prevailing thesis or proposed rule tweak could be overfitting a temporary bull/bear regime or rationalizing FOMO.

### Step 5: Markdown Rule Adjustment Proposal & Git Commit
If quantitative evidence + Devil's Advocate review justifies adjusting `config/investment_constitution.yaml` (e.g., `engine_calibration` parameters):
1. Present a Markdown table showing: Target Path, Current Value, Proposed Value, Sample Evidence IDs, and Devil's Advocate Risks.
2. Wait for explicit user confirmation, then let the user (or confirmed edit) update `config/investment_constitution.yaml`, run `uv run ruff check src tests && uv run pytest -v`, and commit via Git.
