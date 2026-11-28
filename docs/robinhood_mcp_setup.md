# Robinhood 只读直连与零 CSV 同步指南

Reference: [Personal Investment Agent — 产品需求文档 (PRD) v1.2 §8](https://docs.google.com/document/d/1K0IgSPZ8C5N1xXpB6eI7IoZT5rS7ZSOD5oLf9Uv5DiQ/edit?tab=t.0)

本指南说明如何在 **100% 遵守 PRD §7.2 安全红线**（**仅建议、严禁自动下单、严禁保存券商账号密码**）的前提下，通过 MCP 直连 Robinhood 并将持仓/流水自动写入 Supabase PostgreSQL，彻底替代手动上传 CSV。

---

## 1. 安全架构：双重只读锁（Dual Read-Only Lock）

```
Antigravity / sync-robinhood
        │  (stdio JSON-RPC 2.0)
        ▼
┌──────────────────────────────────────────────────────────┐
│  ReadOnlyMcpProxy (investment_agent robinhood-readonly-mcp) │
│  1. tools/list 过滤：移除一切 place/buy/sell/cancel/    │
│     transfer/withdraw/create/delete/close_* 工具         │
│  2. tools/call 拦截：任何非白名单工具直接拒绝 (-32003)   │
└──────────────────────────────────────────────────────────┘
        │  (stdio JSON-RPC 2.0)
        ▼
┌──────────────────────────────────────────────────────────┐
│  Upstream MCP Server                                     │
│  - robinhood-for-agents (--mode standard / --mode web)   │
│  - 或 robinhood-mcp (可选兼容)                           │
└──────────────────────────────────────────────────────────┘
```

- **绝不保存密码**：`robinhood-for-agents` 使用本地 `127.0.0.1` 浏览器 OAuth 回调认证，仅使用 `ROBINHOOD_TOKEN_KEY` 加密缓存 Session Token。不要在 `.env` 或任何配置文件中保存 `ROBINHOOD_USERNAME` / `ROBINHOOD_PASSWORD`。
- **绝不下单**：即便上游暴露了交易或转账工具，也会在 MCP 协议层被 `ReadOnlyMcpProxy` 彻底屏蔽，Antigravity 看不到也无法调用任何写操作。

---

## 2. Standard 模式 vs Web 模式切换

本机默认在 `C:\Users\Bill Xu\.gemini\config\mcp_config.json` 中配置了 **`--backend robinhood-for-agents --mode standard`**（对接 Robinhood 官方托管 Trading MCP，官方接口读取你名下所有 Robinhood 账户持仓，写操作在服务端仅限隔离的 Agentic 子账户且被我方代理屏蔽）。

如果你的 Robinhood 账号尚未开通官方 Agentic MCP 访问权限，只需将 `mcp_config.json` 中的 `"standard"` 改为 `"web"` 即可无缝切换为非官方 Web API 模式：

```json
"args": [
  "-m",
  "investment_agent",
  "robinhood-readonly-mcp",
  "--backend",
  "robinhood-for-agents",
  "--mode",
  "web"
]
```

> 若切到 `web` 模式首次需要 Chrome 登录，也可以直接在终端执行一次官方登录引导命令：
> `bunx robinhood-for-agents login`

---

## 3. 日常使用流程（零 CSV）

### 3.1 首次登录授权
1. 重启或重新加载 Antigravity 中的 MCP Servers，确认 `robinhood-readonly` 状态为已连接。
2. 在 Antigravity 对话中触发一次 Robinhood 账户/持仓查询（如涉及登录，在弹出的官方浏览器页面点击授权即可）。

### 3.2 一键同步 Robinhood → Supabase（含 P0 质检与对账）
配置好 `.env` 中的 `SUPABASE_URL` 与 `SUPABASE_SERVICE_ROLE_KEY` 后，运行：

```powershell
# 方式 1：直接通过只读 MCP 代理拉取并写入 Supabase
uv run python -m investment_agent sync-robinhood --mode standard

# 方式 2：也可先把在对话里拉到的 JSON 保存为临时文件，再离线核对入库
uv run python -m investment_agent sync-robinhood --payload-json data/imports/rh_payload.json
```

`sync-robinhood` 会自动完成：
1. 标准化账户、持仓、现金、已成交订单与分红记录（严格 `Decimal` 精度，无浮点数误差）；
2. SHA-256 交易去重与跨券商内部转账识别；
3. P0 Data Quality Gate（若出现价格过期、缺失成本或对账异常，会落盘 `data_quality_logs` 并拦截正式买卖建议）；
4. 通过校验后写入 Supabase `accounts` / `transactions` / `portfolio_snapshots` / `positions` / `cash_balances`。

### 3.3 每日 06:00 PT 自动简报（读库 + 实时收盘价）

```powershell
# 自动优先从 Supabase 读取最新通过质检的快照，并用 yfinance 拉取最新收盘价重算权重与 PDI 决策
uv run python -m investment_agent daily-briefing --source auto --dry-run

# 若要显式强制从 Supabase 读库
uv run python -m investment_agent daily-briefing --source supabase
```

GitHub Actions (`.github/workflows/daily_briefing.yml`) 会在每个交易日美西 06:00 自动执行 `daily-briefing --source auto`：平时无需再导出或上传任何 CSV；仅在有新交易后按需执行一次 `sync-robinhood` 即可。
