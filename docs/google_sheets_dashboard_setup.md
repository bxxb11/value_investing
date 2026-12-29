# 免费私有 Google Sheets 每日看板 3 分钟部署指南

该方案使用 **Google Sheets（私有）+ Google Apps Script Webhook + GitHub Actions** 实现 \$0 成本、零服务器、手机优先（A–F 竖排）的每日盘后自动更新看板，并契合 `SYS-01` 极简低维护原则。

> **隐私安全提示**：`bxxb11/value_investing` 是公开仓库，请**绝不要**把你的 Google Sheet URL、Webhook URL 或密钥提交到代码里。所有密钥均仅保存在 Google Apps Script 的「脚本属性」和 GitHub Repository Secrets 中。

---

## 第一步：创建私有 Google Sheet 并粘贴脚本（约 1 分钟）

1. 在你的 Google Drive 新建一个空白 Google Sheet（保持**私有 / 仅自己可见**），命名例如 `Personal Investment Dashboard`。
2. 点击顶部菜单：**扩展程序（Extensions）→ Apps Script**。
3. 清空默认代码，将仓库中的 [`scripts/google_apps_script_dashboard.gs`](../scripts/google_apps_script_dashboard.gs) 全文复制粘贴进去，按 `Ctrl+S` / `Cmd+S` 保存。

## 第二步：配置密钥、一键初始化看板并部署 Webhook（约 1.5 分钟）

1. **设置随机密钥**：
   - 在 Apps Script 左侧点击 **项目设置（⚙️）→ 脚本属性（Script Properties）→ 添加脚本属性**。
   - 属性名：`WEBHOOK_SECRET`
   - 属性值：一串高强度随机字符串（例如在终端运行 `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` 生成）。
2. **一键生成 8 个 Tab 与手机优先看板**：
   - 回到 **编辑器（`<>`）**，顶部函数下拉框选择 `setupDashboard`，点击 **运行（Run）**。
   - 首次运行会弹出 Google 授权提示 → 选择你的账号 → `Advanced` → `Go to ... (unsafe)` → `Allow`（这是你自己的私人脚本）。
   - 完成后表格里会出现 8 个 Tab：`📊 Dashboard`、`Holdings`、`Accounts`、`Strategy_Signals`、`History_NLV`、`Goal_Simulator`、`Tax_Saving`、`Overview`。
3. **部署私有 Web App Webhook**：
   - 点击右上角 **部署（Deploy）→ 新建部署（New deployment）**。
   - 类型选择 **Web 应用（Web app）**：
     - **执行身份（Execute as）**：`我（Me）`
     - **谁可以访问（Who has access）**：`所有人（Anyone）` *(脚本仅开放 `doPost` 且首行校验 `WEBHOOK_SECRET`，无密钥无法写入，且不提供任何读取接口)*
   - 点击部署，复制生成的 **Web 应用 URL**（形如 `https://script.google.com/macros/s/.../exec`）。

## 第三步：填写 GitHub Secrets 并手动跑一次（约 30 秒）

打开仓库 Secrets 设置页：  
<https://github.com/bxxb11/value_investing/settings/secrets/actions>

添加以下 3 个 Repository Secrets（原有的 `SUPABASE_*` 和 `SMTP_*` 保持不变）：

| Secret 名称 | 填写内容 |
| :--- | :--- |
| `GSHEETS_WEBHOOK_URL` | 第二步复制的 Apps Script Web 应用 URL |
| `GSHEETS_WEBHOOK_SECRET` | 第二步填入 `WEBHOOK_SECRET` 的同一串随机密钥 |
| `DASHBOARD_URL` *(可选)* | 你的 Google Sheet 浏览器地址，配置后周二/四/日晨报邮件顶部会出现「打开实时看板」按钮 |

然后前往 **Actions → Daily Google Sheets Dashboard → Run workflow**（`dry_run` 保持 `false`）手动触发一次，等约 30 秒打开你的 Google Sheet 或手机 **Google Sheets App**，即可看到完整数据和图表自动刷新！

---

## 升级已有看板脚本（新增 `Tax_Saving` Tab）

如果你此前已部署过 7 Tab 版本看板，按以下 3 步无损升级：

1. 打开 Google Sheet → **扩展程序 → Apps Script**，用最新 [`scripts/google_apps_script_dashboard.gs`](../scripts/google_apps_script_dashboard.gs) 全文覆盖并保存。
2. 在编辑器顶部选择 `setupDashboard` 点击运行（会自动创建 `Tax_Saving` Tab 并在 `📊 Dashboard` 添加税务汇总卡片，不会清空 `History_NLV` 历史净值或 `Goal_Simulator` 蓝底输入）。
3. 点击 **部署 → 管理部署（Manage deployments）→ 编辑（铅笔图标）→ 版本选择「新版本（New version）」→ 部署**（Web App URL 保持不变，无需改 GitHub Secrets）。

---

## 工作日自动更新与 Tab 说明

- **更新频率**：`.github/workflows/daily_dashboard.yml` 在每个美股交易日盘后（**周一至周五 21:45 UTC ≈ 13:45–14:45 PT**）自动执行 `sync-dashboard --source auto`，读取 Supabase 最新快照并用 `yfinance` 刷新盘后收盘价。若当日尚未配置 Secrets，工作流会自动降级为 `--dry-run` 避免误报红灯。
- **不会污染 Supabase**：看板每日的市价重估记录仅按日期 upsert 写入 `History_NLV` Tab，不会往 Supabase 的 `portfolio_snapshots` 写入假券商快照。
- **不会覆写你的试算假设**：`Goal_Simulator` 蓝底输入及 `Tax_Saving` Tab 的蓝底税率/结转亏损/他行盈亏（`B3:B6`）仅在首次不存在时填充默认公式，后续每日刷新永不覆写你的自定义数值。
- **未来升级 Looker Studio（可选）**：所有数据表（`Overview` / `History_NLV` / `Holdings` / `Accounts` / `Strategy_Signals` / `Tax_Saving`）均为扁平标准结构；随时可免费打开 Looker Studio 选择 Google Sheets 数据源直接拖拽出图。
