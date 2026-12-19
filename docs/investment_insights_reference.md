# Personal Investment Insights & Methodology Reference（个人投资心得总览）

> **Canonical Live Source:** [估值的艺术-公司估值方法手册 (Google Doc)](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.0)
>
> 本文档将个人长期沉淀的 Google Doc 投资笔记结构化为仓库内可检索、可引用的知识索引（Reference），用于指导 `skill/` 深度投研工作流以及 `src/investment_agent/` 的估值锚点、PDI 决策纪律与 Pre-Trade Challenge。

---

## 1. Google Doc 分页知识图谱（Tab Directory）

| 分类 | Tab 标题 | 直达链接 | 核心内容摘要 | 对应项目集成点 |
| :--- | :--- | :--- | :--- | :--- |
| **跨书共识** | **十大经典共识** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.yoimf4rdr90) | 精选个人书架 10 本跨流派投资经典（巴菲特、芒格、马克斯、林奇、豪泽尔、李录、邱国鹭、段永平、塔勒布、马尔基尔），提炼 9 大高共识铁律、4 大流派分歧边界与 P0–P4 系统映射（仓库完整版见 [investment_consensus_matrix.md](investment_consensus_matrix.md)）。 | 全栈 P0–P4 决策矩阵、`config/investment_constitution.yaml`、Pre-Trade Challenge |
| **定投实证** | **VOO 定投策略回测** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.17eyhk4h1ajy) | 基于 1993–2026 真实复权数据与 FRED 国债利率回测 17 套定投/择时策略，揭示高现金拖累与频繁卖出税损，提炼 VIX/回撤安全垫雏形。 | `strategy/engine.py` |
| **定投定案** | **多因子定投方案对比** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.crahbqsad6yj) | 基于 Shiller ECY、FRED BAA10Y、AQR、Daryanani 5/25 与 Faber 等文献实测 6 大候选方案；最终拍板落地 **方案 5+3 融合版**（多桶核心 ETF 零卖股低配路由 + 静态 5% SGOV 三因子共振安全垫）。 | `config/investment_constitution.yaml` (`v1.2`)、`data_sources/macro_signals.py`、`strategy/engine.py`、`briefing/generator.py`、`macro-shield` CLI |
| **定投心法** | **《持续买入》** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.6211vzeht3pj) | `[美]尼克·马吉奥利`《持续买入》（*Just Keep Buying*）全书 20 章详略精解（储蓄篇量化公式速查 + 投资篇逐章拆解与微信读书热门金句）、与《十大经典共识》C1–C9 硬核联动对照，以及对已落地**方案 5+3**的压力测试与 v1.3 待迭代清单（Tax Location / 卖出三理由白名单 / 50% 加薪上调定投 / SoRR 滑道）。 | `strategy/engine.py`、`decisions/challenge.py`、`config/investment_constitution.yaml` (v1.3 候选) |
| **估值与财报** | **《估值的艺术》** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.0) | 尼古拉斯·斯密德林第 7–9 章提炼：四层估值架构（A 相对倍数筛选 → C 公允倍数定价 → B 绝对估值 DCF / 反向 DCF → D 清算/净流动资产兜底）、20 种估值方法对照表、决策树、公式速查与 10 大常见陷阱。核心理念：**倍数是折叠起来的 DCF**。 | `skill/references/valuation-methods.md`、P3 Valuation Margin of Safety、Google Sheets `Valuation Anchors` |
| **投资心理学** | **《投资心理学》** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.dg41tal86ps7) | `[日]上冈正明`《投资心理学：给普通人的顶级投资法则》微信读书 Top 20 最受欢迎划线精选与个人笔记：入场点与钟摆规律、损失厌恶/参照依赖/敏感度递减/禀赋效应等行为偏差、FOMO 与情绪隔离、逆向思维及防呆实操机制。 | P4 Market Sentiment、5-Question Pre-Trade Challenge、`Decision Log`、`skill/references/contrarian-signals.md` |
| **估值与财报** | **美投 - 看财报** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.vkb7a9mcbcjb) | 快速看财报、盈利模式拆解、管理层评估与 P/E 估值实务要点。 | `skill/references/earnings-quality-framework.md`、Step 3 Earnings Quality |
| **投资哲学** | **Wisdom** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.9hvj232zwl4s) | 长期投资格言、复利心法与个人投资原则摘录。 | `config/investment_constitution.yaml`、Pre-Trade Challenge |
| **投研框架** | **巴菲特方法论** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.drzja9mbbgq7) | 七大检查清单：盈利质量与回报、财务稳健性、会计质量与异常信号、护城河、资本配置与管理层、估值与安全边际、定性与外部信息。 | `skill/SKILL.md` Steps 2–5、`moat-framework.md`、`capital-allocation-framework.md` |
| **投研框架** | **5+2 分析法** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.vpphnni0rfaw) | 标准化个股深度研究七步法（行业、商业模式、管理层、财报、估值 + 投资逻辑、核心风险）。 | `skill/references/memo-template.md`、P2 Fundamental Thesis Validity |
| **投研框架** | **5+2 行业研究** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.dlu1b4kzkyd1) | 自上而下的行业格局、竞争壁垒与周期定位研究模板。 | `skill/SKILL.md` Path B (Top-Down) |
| **投研框架** | **行研** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.fajf8awakwoh) | 行业研究要点与信息收集清单。 | `skill/SKILL.md` Path B (Top-Down) |
| **案例复盘** | **5+2 麦当劳** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.r4402h436x9y) | MCD 完整 5+2 分析实战：行业、特许经营商业模式、管理层、财报、估值、买入逻辑与风险。 | 个股 Investment Memo 范例 |
| **案例复盘** | **5+2 礼来** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.hwqvia9k6hk2) | LLY 完整 5+2 分析实战：医药研发管线、竞争壁垒、财报、估值与核心风险。 | 个股 Investment Memo 范例 |
| **案例复盘** | **倍数法 pltr** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.rzbh5nxz9o2t) | PLTR 估值拆解：倍数法、DCF 法、乐观/悲观情景分析与高成长股估值局限性。 | P3 Bear / Base / Bull 估值锚点范例 |
| **草稿/备忘** | **标签页 4** | [打开 Tab](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.8d1v9nw4jkv1) | 临时笔记与待整理素材。 | — |

---

## 2. 核心心得速查（可直接供 Agent 决策引用）

### 2.1 估值四层工作流（源自 `《估值的艺术》`）
1. **A 层（相对倍数筛选）**：用 P/E、P/B、EV/EBIT 快速排除明显高估标的，**绝不作为买入理由**。
2. **C 层（公允倍数定价）**：由 ROE、增长率、利润率与要求回报率反推“基本面应得倍数”，与市场实际倍数对比寻找错价。
3. **B 层（DCF / 反向 DCF 验证）**：检验市场当前股价隐含的增长与折现假设是否合理。
4. **D 层（资产法兜底）**：用清算价值 / NCAV 测算最坏情况下的安全垫，辅助决定仓位与安全边际。

### 2.2 行为金融与交易纪律（源自 `《投资心理学》`）
- **核心心法**：*"因为市场的规律是，如果无法保持‘制胜的心理状态’，资产不仅不会增加，反而会不断减少。"*
- **入场与周期**：等到便宜再买、涨高再卖（#1）；入场点决定赔率（#3）；不破产的优质股如钟摆波动（#12），在底部区间分批建仓、放弃鱼头鱼尾（#13、#16）；保留现金等待击球区本身就是顶级策略（#5）。
- **警惕四大行为偏差**：
  - **前景理论与损失厌恶（#6、#8）**：盈利时急于落袋，大亏后反而孤注一掷想一把翻本。
  - **敏感度递减偏差（#4）**：随着浮亏扩大对亏损逐渐麻木，拒绝执行既定止损/Kill Criteria。
  - **踏空焦虑 FOMO（#7、#17）**：关注股暴涨或与他人攀比时最容易情绪化追高。
  - **禀赋效应与泡沫临界点（#19、#20）**：当所有市场参与者都已持有、无人接盘时，即便是好公司也会失去上涨动力。
- **双系统与防呆机制**：先直觉初筛、再逻辑复核（#10）；故意延迟动用资金实现物理降温；记录监控名单与规则，不受媒体与群体情绪左右（#2、#14、#18）。

---

## 3. 与 `value_investing` 项目的系统集成路线图

| 项目模块 | 当前机制 | 可集成的个人心得来源 | 落地方向 |
| :--- | :--- | :--- | :--- |
| **P2 Fundamental Thesis Validity** | `investment_theses` 状态校验（`active` / `watch` / `invalidated`） | `巴菲特方法论`、`5+2 分析法`、`美投 - 看财报` | 在生成或复审个股 thesis 时，按 5+2 与巴菲特七大维度检查护城河、会计异常信号与 Kill Criteria。 |
| **P3 Valuation Margin of Safety** | Bear / Base / Bull 三档锚点驱动五档操作建议 | `《估值的艺术》`、`倍数法 pltr` | 将 Bear/Base/Bull 锚点与四层估值法对齐（Bear 对齐 D 层/悲观情景，Base 对齐 C/B 层公允价值，Bull 对齐乐观情景）。 |
| **P4 Market Sentiment & Pre-Trade Challenge** | 5 问交易前挑战 + 三态 `Decision Log` | `《投资心理学》`、`Wisdom` | 在 FOMO 追高（偏离锚点或短期暴涨）或深套加仓（触发敏感度递减/翻本心理）时，自动提示对应行为偏差与延迟冷静规则。 |
| **Research Skill (`skill/`)** | 8 步 Value Investing Agent Team | 全量 Tabs（含 MCD / LLY / PLTR 复盘） | 执行深度个股分析时，结合个人偏好框架与历史复盘风格产出 `.docx` Investment Memo。 |

---

## 4. 维护与同步约定

- **单一真源（Single Source of Truth）**：深度笔记、读书划线与个股长文复盘继续维护在 Google Doc [估值的艺术-公司估值方法手册](https://docs.google.com/document/d/1pRrAZlVEdUY6kbWvhtjHUKVbUzGxma-if-TX9rd-v84/edit?tab=t.0) 中。
- **按 Tab 精准读取/更新**：后续 Agent 如需读取最新心得或新增书摘，应通过 `gdocs readonly list-tabs` 定位目标 `--tab` ID，仅针对指定 Tab 读写，避免影响其他 Tab。
- **定期回写索引**：当 Google Doc 新增重要书摘（如通过微信读书 `weread-skills` 导入）或新方法论 Tab 时，同步更新本文件的「分页知识图谱」与「核心心得速查」。
