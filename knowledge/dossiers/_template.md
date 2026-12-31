---
ticker: "TICKER"
asset_track: "SATELLITE_STOCK"       # CORE_ETF | SATELLITE_STOCK
status: "healthy"                    # healthy | watch | deteriorating | invalidated
last_reviewed: "YYYY-MM-DD"          # 必填：> 120 天或早于最新 10-K/10-Q 触发 GRAY_DATA_MISSING
valid_until: "YYYY-MM-DD"            # 必填：过期后触发 GRAY_DATA_MISSING（除非存在更高优先级熔断）
effective_window_start: "YYYY-QX"    # 节点 2：当前商业模式定型季度（禁止写死 5Y/10Y）
window_locked_in_dossier: false      # 首次人工复核拐点后置 true 锁定
primary_gate_metric: "P/FCF"         # 节点 2：唯一主判锚（P/FCF | P/True FCF | Forward P/E | Forward 12M P/E）
percentile_confidence: "MISSING"     # HIGH (>=12季且有分位) | LOW (<12季) | MISSING (缺精确分位)
deep_buy_low_price: null             # PRD v1.8 四档区间：P20 深买下沿
buy_zone_price: null                 # 节点 2 -> 节点 3 契约：HIGH 置信 P30 深买上限（LOW/MISSING 填 null）
starter_buy_price: null              # PRD v1.8 四档区间：P45 合理建仓上限（配 IRR >= 10%）
fair_value_mid_price: null           # PRD v1.8 四档区间：P50 公允中枢
fair_value_high_price: null          # PRD v1.8 四档区间：P65 公允上沿
trim_zone_price: null                # PRD v1.8 四档区间：P85 泡沫止盈触发线
estimated_5y_irr_pct: null           # PRD v1.8：由 research-pack 确定性估算的 5Y 隐含年化回报 (%)
business_cyclicality: "STABLE_COMPOUNDER"  # STABLE_COMPOUNDER | CYCLICAL_OR_CAPEX_DRIVEN | FINANCIAL_OR_REIT | ETF_INDEX
profit_engine: ""                    # 节点 1（撕标签）：真实利润引擎
industry_slug: ""                    # 推荐关联 knowledge/industries/<slug>.md（仅参考背景，非阻断）
initial_target_weight_pct: 6.0       # 单只卫星初始目标权重（默认 5%-7%，分 3 梯队建仓）
guidance_trend: "MISSING"            # 美股铁律 2：RAISED | INLINE | CUT | MISSING（CUT 强制拦在黄灯，严禁接飞刀）
roic_ttm_pct: null                   # 美股铁律 1：TTM ROIC (%)，由 research-pack 确定性计算
net_share_change_3y_pct: null        # 美股铁律 3：3 年稀释后总股本变动率 (%)，负值代表真缩股
sbc_pct_of_fcf: null                 # 美股铁律 3：TTM SBC 占 FCF 比例 (%)
red_team_status: "SKIPPED"           # Layer 2 红队：PASSED | CONCERNS_UNRESOLVED | SKIPPED（未化解强制拦在黄灯）
red_team_concerns: []                # 红队提出的高危异议清单
circuit_breaker_flags: []            # 非空即最高优先级触发 CIRCUIT_BREAKER_HOLD（高于 GRAY）
unfreeze_conditions: []              # 对称解封条件列表：[{condition, status: pending|cleared, verification_source}]
kill_criteria_triggered: false       # true 即触发 EXIT_KILL_CRITERIA（无视税负清仓）
kill_criteria_reasons: []            # 已触发的 Kill Criteria 证据列表
research_signal: "GRAY_DATA_MISSING" # CIRCUIT_BREAKER_HOLD | EXIT_KILL_CRITERIA | GRAY_DATA_MISSING | PROFIT_TAKE_TRIM | YELLOW_ANTI_FOMO | GREEN_STARTER | GREEN_BUY_ZONE
tags: []
---
# <TICKER> 复利研究档案（PRD v1.8 / Skill v1.4.0）

## 1. 一句话核心论点（供日报与快速 Recall）
<!-- 用 1-2 句大白话写清商业核心与为什么它值得占卫星仓位 -->

## 2. 节点 1：撕标签（真实利润引擎 & 周期属性 & 屏蔽噪音）
- **引擎分类**：`SINGLE_ENGINE` / `DUAL_ENGINE` / `MULTI_ENGINE_CONGLOMERATE` / `LOSS_MAKING_FALLBACK`
- **SEC 10-K/10-Q 分部营业利润拆解**（来源：`slice-filing`）：
- **需屏蔽的 2–3 个传统行业噪音指标**：
  1.
  2.

## 3. 节点 2：动态窗口定标尺与美股三铁律量化体检（来源：`research-pack`）
- **商业模式质变拐点与 `effective_window_start` 锁定依据**：
- **铁律 1（Forward PE + True FCF + ROE/ROIC）**：主判锚与交叉校验、`ROE/ROIC` 5–10Y 趋势、10Y 美债利差与周期顶校验。
- **铁律 2（Guidance + 业绩拐点）**：最新财报 EPS Beat/Miss、管理层下季/全年指引方向（`guidance_trend`）与 30d 预期修正趋势。
- **铁律 3（净回购 Buyback - SBC + 总股本变化）**：`True FCF = FCF - SBC`、`True Buyback = Repurchases - SBC`、净股东回报率及 3Y/5Y 总股本变化率。
- **动态窗口 30% 分位买入线 (`buy_zone_price`) 与 1–2 句分位含义推理**：

## 4. 5 格体检卡（逐项标注“通过 / 警示 / 不通过”及一手依据）
| 体检维度 | 结论 | 白话一句话结论 | 一手指标 / 证据 |
| :--- | :---: | :--- | :--- |
| 1. 商业引擎、ROIC 与真实自由现金流（OCF / FCF / FCF-SBC） | 通过 / 警示 / 不通过 | | |
| 2. 护城河、业绩指引（Guidance）与下游买单方 | 通过 / 警示 / 不通过 | | |
| 3. 资产负债、资本配置（净回购 & 3Y 总股本）与治理红线（12b-25） | 通过 / 警示 / 不通过 | | |
| 4. 赔率（Forward PE / 30% 分位 `buy_zone_price` / 10Y 美债利差） | 通过 / 警示 / 不通过 | | |
| 5. Kill Criteria 底线 | 通过 / 警示 / 不通过 | | |

## 5. 空头红队对抗记录（Adversarial Bear Review — 独立上下文）
- **红队裁决状态 (`red_team_status`)**：`PASSED` / `CONCERNS_UNRESOLVED` / `SKIPPED`
- **红队围绕美股三铁律的核心质疑**：
  1. *反价值陷阱（ROIC/护城河）*：
  2. *反左侧接飞刀（Guidance/增速失速）*：
  3. *反伪股东回报（SBC 稀释/总股本）*：
- **多头回应与最终裁决理由**：

## 6. 费曼自述关（`INITIAL_ENTRY` 建仓前必填，严禁复制 AI 摘要）
1. **如果未来 1 年股价腰斩但核心引擎没坏，你凭哪 1 个可验证的财务指标决定拿住而不是割肉？**
   -
2. **什么具体事件发生时，说明你最初的买入逻辑已经彻底证伪，必须无条件清仓？**
   -

## 7. 增量演变日志（按时间倒序，仅记 Delta）
- **YYYY-MM-DD**：首次建档。
