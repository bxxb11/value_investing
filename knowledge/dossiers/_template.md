---
ticker: "TICKER"
asset_track: "SATELLITE_STOCK"       # CORE_ETF | SATELLITE_STOCK
status: "healthy"                    # healthy | watch | deteriorating | invalidated
last_reviewed: "YYYY-MM-DD"          # 必填：> 120 天或早于最新 10-K/10-Q 触发 GRAY_DATA_MISSING
valid_until: "YYYY-MM-DD"            # 必填：过期后触发 GRAY_DATA_MISSING（除非存在更高优先级熔断）
effective_window_start: "YYYY-QX"    # 节点 2：当前商业模式定型季度（禁止写死 5Y/10Y）
window_locked_in_dossier: false      # 首次人工复核拐点后置 true 锁定
primary_gate_metric: "P/FCF"         # 节点 2：唯一主判锚（P/FCF | Forward P/E | Forward 12M P/E）
percentile_confidence: "MISSING"     # HIGH (>=12季且有分位) | LOW (<12季) | MISSING (缺精确分位)
buy_zone_price: null                 # 节点 2 -> 节点 3 契约：HIGH 置信 30% 分位买入价（LOW/MISSING 填 null）
business_cyclicality: "STABLE_COMPOUNDER"  # STABLE_COMPOUNDER | CYCLICAL_OR_CAPEX_DRIVEN | FINANCIAL_OR_REIT | ETF_INDEX
profit_engine: ""                    # 节点 1（撕标签）：真实利润引擎
circuit_breaker_flags: []            # 非空即最高优先级触发 CIRCUIT_BREAKER_HOLD（高于 GRAY）
unfreeze_conditions: []              # 对称解封条件列表：[{condition, status: pending|cleared, verification_source}]
research_signal: "GRAY_DATA_MISSING" # CIRCUIT_BREAKER_HOLD | GRAY_DATA_MISSING | YELLOW_ANTI_FOMO | GREEN_BUY_ZONE
tags: []
---
# <TICKER> 复利研究档案（PRD v1.6.1 / Skill v1.2.1）

## 1. 一句话核心论点（供日报与快速 Recall）
<!-- 用 1-2 句大白话写清商业核心与为什么它值得占卫星仓位 -->

## 2. 节点 1：撕标签（真实利润引擎 & 周期属性 & 屏蔽噪音）
- **引擎分类**：`SINGLE_ENGINE` / `DUAL_ENGINE` / `MULTI_ENGINE_CONGLOMERATE` / `LOSS_MAKING_FALLBACK`
- **SEC 10-K/10-Q 分部营业利润拆解**：
- **需屏蔽的 2–3 个传统行业噪音指标**：
  1.
  2.

## 3. 节点 2：动态窗口定标尺与合理性校验
- **商业模式质变拐点与 `effective_window_start` 锁定依据**：
- **唯一主判锚 (`primary_gate_metric`) 与交叉校验 (`cross_check_metrics`)**：
- **绝对合理性校验（相对 10Y 美债利差 + 隐含 5Y 增速）与周期利润率高位校验**：
- **动态窗口 30% 分位买入线 (`buy_zone_price`) 与 1–2 句分位含义推理**：

## 4. 5 格体检卡（逐项标注“通过 / 警示 / 不通过”及一手依据）
| 体检维度 | 结论 | 白话一句话结论 | 一手指标 / 证据 |
| :--- | :---: | :--- | :--- |
| 1. 商业引擎与现金流质量（TTM OCF vs TTM FCF） | 通过 / 警示 / 不通过 | | |
| 2. 护城河与下游买单方 | 通过 / 警示 / 不通过 | | |
| 3. 资产负债与治理红线（12b-25 / ICFR / 审计） | 通过 / 警示 / 不通过 | | |
| 4. 赔率、短窗置信度与绝对估值 | 通过 / 警示 / 不通过 | | |
| 5. Kill Criteria 底线 | 通过 / 警示 / 不通过 | | |

## 5. 费曼自述关（`INITIAL_ENTRY` 建仓前必填，严禁复制 AI 摘要）
1. **如果未来 1 年股价腰斩但核心引擎没坏，你凭哪 1 个可验证的财务指标决定拿住而不是割肉？**
   -
2. **什么具体事件发生时，说明你最初的买入逻辑已经彻底证伪，必须无条件清仓？**
   -

## 6. 增量演变日志（按时间倒序，仅记 Delta）
- **YYYY-MM-DD**：首次建档。
