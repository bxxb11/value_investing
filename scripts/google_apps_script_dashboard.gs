/**
 * Personal Investment Agent — Private Google Sheets Dashboard & Webhook Receiver
 *
 * Security model:
 * - Exposes ONLY doPost(e) (never doGet).
 * - Requires Script Property `WEBHOOK_SECRET` matching `body.secret` in constant time.
 * - Uses LockService to serialize concurrent writes.
 *
 * One-time setup:
 * 1. Paste this script into Extensions -> Apps Script of a private Google Sheet.
 * 2. Project Settings -> Script Properties -> add `WEBHOOK_SECRET` (long random string).
 * 3. Run `setupDashboard()` once from the editor and grant Sheets permissions.
 * 4. Deploy -> New deployment -> Web app (Execute as: Me, Who has access: Anyone).
 * 5. Save the Web app URL & secret in GitHub Repo Secrets:
 *    - GSHEETS_WEBHOOK_URL
 *    - GSHEETS_WEBHOOK_SECRET
 *    - DASHBOARD_URL (optional link to this Sheet for email CTA button)
 */

var TAB_NAMES = {
  DASHBOARD: "📊 Dashboard",
  HOLDINGS: "Holdings",
  ACCOUNTS: "Accounts",
  STRATEGY: "Strategy_Signals",
  HISTORY: "History_NLV",
  GOAL: "Goal_Simulator",
  TAX: "Tax_Saving",
  OVERVIEW: "Overview",
};

var HISTORY_HEADER = [
  "日期",
  "总净值(含401k)",
  "可交易净值",
  "持仓市值",
  "现金/SGOV",
  "历史峰值",
  "组合回撤",
  "VOO距ATH回撤",
  "HY_OAS",
  "数据来源",
];

var STRATEGY_ANCHORS = {
  bucket_summary: 1,
  sleeve_dca: 7,
  index_valuations: 20,
  shield_ladder: 26,
  alerts_and_triggers: 33,
  satellite_watchlist: 50,
};

var THEME = {
  BG: "#F1F5F9",
  CARD_BG: "#FFFFFF",
  SUB_BG: "#F8FAFC",
  HEADER_BG: "#0F172A",
  HEADER_FG: "#FFFFFF",
  ACCENT: "#2563EB",
  TEXT: "#0F172A",
  MUTED: "#64748B",
  BORDER: "#CBD5E1",
  GREEN_BG: "#DCFCE7",
  GREEN_FG: "#166534",
  AMBER_BG: "#FEF3C7",
  AMBER_FG: "#92400E",
  RED_BG: "#FEE2E2",
  RED_FG: "#991B1B",
  GRAY_BG: "#E2E8F0",
  GRAY_FG: "#334155",
  INPUT_BG: "#DBEAFE",
  INPUT_FG: "#1E3A8A",
};

function jsonResponse_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(
    ContentService.MimeType.JSON
  );
}

function constantTimeEquals_(a, b) {
  if (typeof a !== "string" || typeof b !== "string") {
    return false;
  }
  var lenA = a.length;
  var lenB = b.length;
  var diff = lenA ^ lenB;
  var maxLen = Math.max(lenA, lenB);
  for (var i = 0; i < maxLen; i++) {
    var ca = i < lenA ? a.charCodeAt(i) : 0;
    var cb = i < lenB ? b.charCodeAt(i) : 0;
    diff |= ca ^ cb;
  }
  return diff === 0 && lenA > 0;
}

function doPost(e) {
  var expectedSecret =
    PropertiesService.getScriptProperties().getProperty("WEBHOOK_SECRET") || "";
  if (!expectedSecret) {
    return jsonResponse_({ ok: false, error: "Server secret not configured" });
  }

  var parsed;
  try {
    parsed = JSON.parse((e && e.postData && e.postData.contents) || "{}");
  } catch (err) {
    return jsonResponse_({ ok: false, error: "Invalid JSON body" });
  }

  if (!constantTimeEquals_(String(parsed.secret || ""), expectedSecret)) {
    return jsonResponse_({ ok: false, error: "Unauthorized" });
  }

  var payload = parsed.payload;
  if (!payload || typeof payload !== "object") {
    return jsonResponse_({ ok: false, error: "Missing payload object" });
  }

  var lock = LockService.getScriptLock();
  try {
    lock.waitLock(25000);
    var summary = applyDashboardPayload_(payload);
    return jsonResponse_({
      ok: true,
      updated_tabs: summary.updatedTabs,
      history_rows_total: summary.historyRowsTotal,
    });
  } catch (err) {
    return jsonResponse_({ ok: false, error: String(err && err.message ? err.message : err) });
  } finally {
    try {
      lock.releaseLock();
    } catch (_) {
      // ignore if lock not held
    }
  }
}

function getOrCreateSheet_(ss, name) {
  var sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
  }
  return sheet;
}

function normalizeRect_(rows) {
  if (!rows || !rows.length) {
    return [[""]];
  }
  var maxCols = 1;
  for (var i = 0; i < rows.length; i++) {
    if (Array.isArray(rows[i]) && rows[i].length > maxCols) {
      maxCols = rows[i].length;
    }
  }
  var out = [];
  for (var r = 0; r < rows.length; r++) {
    var src = Array.isArray(rows[r]) ? rows[r] : [rows[r]];
    var dst = [];
    for (var c = 0; c < maxCols; c++) {
      var val = c < src.length ? src[c] : "";
      if (val === null || val === undefined) {
        val = "";
      }
      dst.push(val);
    }
    out.push(dst);
  }
  return out;
}

function formatDateKey_(val, tz) {
  if (val instanceof Date) {
    return Utilities.formatDate(val, tz, "yyyy-MM-dd");
  }
  var s = String(val || "").trim();
  if (s.length >= 10 && /^\d{4}-\d{2}-\d{2}/.test(s)) {
    return s.slice(0, 10);
  }
  return "";
}

function writeFullTable_(sheet, rows) {
  var rect = normalizeRect_(rows);
  var existingFilter = sheet.getFilter();
  if (existingFilter) {
    existingFilter.remove();
  }
  sheet.clearContents();
  sheet.getRange(1, 1, rect.length, rect[0].length).setValues(rect);
  return rect;
}

function styleHeaderRow_(sheet, numCols) {
  var hdr = sheet.getRange(1, 1, 1, numCols);
  hdr
    .setBackground(THEME.HEADER_BG)
    .setFontColor(THEME.HEADER_FG)
    .setFontWeight("bold")
    .setFontSize(10)
    .setVerticalAlignment("middle")
    .setWrap(true);
  sheet.setRowHeight(1, 28);
  sheet.setFrozenRows(1);
}

function ensureSheetSize_(sheet, minRows, minCols) {
  if (sheet.getMaxRows() < minRows) {
    sheet.insertRowsAfter(sheet.getMaxRows(), minRows - sheet.getMaxRows());
  }
  if (sheet.getMaxColumns() < minCols) {
    sheet.insertColumnsAfter(sheet.getMaxColumns(), minCols - sheet.getMaxColumns());
  }
}

function applyDashboardPayload_(payload) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var tz = ss.getSpreadsheetTimeZone() || "America/Los_Angeles";
  var updatedTabs = [];

  // 1. Overview (flat Key-Value source table for VLOOKUP formulas)
  if (Array.isArray(payload.overview) && payload.overview.length > 0) {
    var ovSheet = getOrCreateSheet_(ss, TAB_NAMES.OVERVIEW);
    var ovRect = writeFullTable_(ovSheet, payload.overview);
    styleHeaderRow_(ovSheet, ovRect[0].length);
    ovSheet.setColumnWidths(1, 1, 210);
    ovSheet.setColumnWidths(2, 1, 220);
    ovSheet.setColumnWidths(3, 1, 180);
    ovSheet.setColumnWidths(4, 1, 200);
    formatOverviewValues_(ovSheet, ovRect.length);
    updatedTabs.push(TAB_NAMES.OVERVIEW);
  }

  // 2. Accounts
  if (Array.isArray(payload.accounts) && payload.accounts.length > 0) {
    var acSheet = getOrCreateSheet_(ss, TAB_NAMES.ACCOUNTS);
    var acRect = writeFullTable_(acSheet, payload.accounts);
    styleHeaderRow_(acSheet, acRect[0].length);
    formatAccountsSheet_(acSheet, acRect.length);
    updatedTabs.push(TAB_NAMES.ACCOUNTS);
  }

  // 3. Holdings (full non-truncated list with filters & conditional formatting)
  if (Array.isArray(payload.holdings) && payload.holdings.length > 0) {
    var hSheet = getOrCreateSheet_(ss, TAB_NAMES.HOLDINGS);
    var hRect = writeFullTable_(hSheet, payload.holdings);
    styleHeaderRow_(hSheet, hRect[0].length);
    formatHoldingsSheet_(hSheet, hRect.length, hRect[0].length);
    updatedTabs.push(TAB_NAMES.HOLDINGS);
  }

  // 4. Strategy_Signals (fixed anchor blocks so Dashboard charts stay wired)
  if (payload.strategy_blocks && typeof payload.strategy_blocks === "object") {
    var stSheet = getOrCreateSheet_(ss, TAB_NAMES.STRATEGY);
    stSheet.clearContents();
    stSheet.clearFormats();
    ensureSheetSize_(stSheet, 75, 11);

    var blockOrder = [
      "bucket_summary",
      "sleeve_dca",
      "index_valuations",
      "shield_ladder",
      "alerts_and_triggers",
      "satellite_watchlist",
    ];
    for (var i = 0; i < blockOrder.length; i++) {
      var key = blockOrder[i];
      var rows = payload.strategy_blocks[key];
      if (!Array.isArray(rows) || !rows.length) {
        continue;
      }
      var startRow = STRATEGY_ANCHORS[key];
      var rect = normalizeRect_(rows);
      ensureSheetSize_(stSheet, startRow + rect.length + 2, rect[0].length);
      stSheet.getRange(startRow, 1, rect.length, rect[0].length).setValues(rect);
      stSheet
        .getRange(startRow, 1, 1, rect[0].length)
        .setBackground(THEME.HEADER_BG)
        .setFontColor(THEME.HEADER_FG)
        .setFontWeight("bold");
      formatStrategyBlock_(stSheet, key, startRow, rect.length);
    }
    stSheet.setColumnWidth(1, 150);
    stSheet.setColumnWidth(2, 110);
    stSheet.setColumnWidth(3, 110);
    stSheet.setColumnWidth(4, 260);
    updatedTabs.push(TAB_NAMES.STRATEGY);
  }

  // 5. History_NLV (date-keyed upsert + chronological sort + live peak/drawdown formulas)
  var historyRowsTotal = 0;
  if (Array.isArray(payload.history_nlv_rows)) {
    var histSheet = getOrCreateSheet_(ss, TAB_NAMES.HISTORY);
    historyRowsTotal = upsertHistoryRows_(histSheet, payload.history_nlv_rows, tz);
    updatedTabs.push(TAB_NAMES.HISTORY);
  }

  // 6. Tax_Saving (preserves user-edited blue assumption cells B3:B6)
  if (payload.tax_blocks && typeof payload.tax_blocks === "object") {
    updateTaxSavingTab_(ss, payload.tax_blocks);
    updatedTabs.push(TAB_NAMES.TAX);
  }

  // Initialize Goal_Simulator / Dashboard only if missing (never overwrite user Goal inputs!)
  var goalSheet = ss.getSheetByName(TAB_NAMES.GOAL);
  if (!goalSheet || goalSheet.getLastRow() === 0) {
    buildGoalSimulatorTab_(ss);
  }
  var dashSheet = ss.getSheetByName(TAB_NAMES.DASHBOARD);
  if (!dashSheet || dashSheet.getLastRow() === 0) {
    buildMobileDashboardTab_(ss);
  }

  return {
    updatedTabs: updatedTabs,
    historyRowsTotal: historyRowsTotal,
  };
}

function upsertHistoryRows_(sheet, incomingRows, tz) {
  var byDate = {};
  var lastRow = sheet.getLastRow();
  if (lastRow >= 2) {
    var existing = sheet.getRange(2, 1, lastRow - 1, HISTORY_HEADER.length).getValues();
    for (var i = 0; i < existing.length; i++) {
      var r = existing[i];
      var dk = formatDateKey_(r[0], tz);
      if (!dk) {
        continue;
      }
      byDate[dk] = [
        dk,
        r[1],
        r[2],
        r[3],
        r[4],
        "",
        "",
        r[7],
        r[8],
        r[9] || "existing",
      ];
    }
  }

  for (var j = 0; j < incomingRows.length; j++) {
    var inc = incomingRows[j];
    if (!Array.isArray(inc) || inc.length < 2) {
      continue;
    }
    var idk = formatDateKey_(inc[0], tz);
    if (!idk) {
      continue;
    }
    var incomingSource = String(inc[9] || "daily_mtm");
    var prev = byDate[idk];
    if (prev && String(prev[9]) === "daily_mtm" && incomingSource === "supabase_snapshot") {
      continue;
    }
    byDate[idk] = [
      idk,
      inc[1] === null || inc[1] === undefined ? "" : inc[1],
      inc[2] === null || inc[2] === undefined ? "" : inc[2],
      inc[3] === null || inc[3] === undefined ? "" : inc[3],
      inc[4] === null || inc[4] === undefined ? "" : inc[4],
      "",
      "",
      inc[7] === null || inc[7] === undefined ? "" : inc[7],
      inc[8] === null || inc[8] === undefined ? "" : inc[8],
      incomingSource,
    ];
  }

  var dates = Object.keys(byDate).sort();
  var outRows = [];
  for (var k = 0; k < dates.length; k++) {
    var rowNum = k + 2;
    var row = byDate[dates[k]];
    row[5] = "=MAX($B$2:B" + rowNum + ")";
    row[6] = "=IF(F" + rowNum + ">0,(B" + rowNum + "-F" + rowNum + ")/F" + rowNum + ",0)";
    outRows.push(row);
  }

  sheet.clearContents();
  sheet.getRange(1, 1, 1, HISTORY_HEADER.length).setValues([HISTORY_HEADER]);
  styleHeaderRow_(sheet, HISTORY_HEADER.length);
  if (outRows.length > 0) {
    ensureSheetSize_(sheet, outRows.length + 10, HISTORY_HEADER.length);
    sheet.getRange(2, 1, outRows.length, HISTORY_HEADER.length).setValues(outRows);
    sheet.getRange(2, 1, outRows.length, 1).setNumberFormat("yyyy-mm-dd");
    sheet.getRange(2, 2, outRows.length, 5).setNumberFormat("$#,##0.00");
    sheet.getRange(2, 7, outRows.length, 3).setNumberFormat("0.00%");
  }
  sheet.setColumnWidth(1, 105);
  sheet.setColumnWidths(2, 5, 115);
  sheet.setColumnWidths(7, 3, 105);
  sheet.setColumnWidth(10, 125);
  return outRows.length;
}

function formatOverviewValues_(sheet, numRows) {
  if (numRows < 2) {
    return;
  }
  var keys = sheet.getRange(2, 1, numRows - 1, 1).getValues();
  for (var i = 0; i < keys.length; i++) {
    var k = String(keys[i][0] || "");
    var cell = sheet.getRange(i + 2, 2);
    if (/_usd$/.test(k)) {
      cell.setNumberFormat("$#,##0.00");
    } else if (/_pct$/.test(k)) {
      cell.setNumberFormat("0.00%");
    } else if (/_pe$/.test(k)) {
      cell.setNumberFormat("0.00");
    }
  }
}

function formatAccountsSheet_(sheet, numRows) {
  sheet.setColumnWidth(1, 210);
  sheet.setColumnWidth(2, 115);
  sheet.setColumnWidth(3, 85);
  sheet.setColumnWidth(4, 95);
  sheet.setColumnWidth(5, 115);
  sheet.setColumnWidths(6, 2, 110);
  sheet.setColumnWidth(8, 85);
  sheet.setColumnWidth(9, 110);
  if (numRows >= 2) {
    sheet.getRange(2, 2, numRows - 1, 1).setNumberFormat("$#,##0.00");
    sheet.getRange(2, 3, numRows - 1, 1).setNumberFormat("0.0%");
    sheet.getRange(2, 6, numRows - 1, 2).setNumberFormat("$#,##0.00");
    sheet.getRange(2, 8, numRows - 1, 1).setNumberFormat("#,##0");
  }
}

function formatHoldingsSheet_(sheet, numRows, numCols) {
  var widths = [
    78, 95, 175, 88, 98, 82, 88, 88, 108, 108, 82, 82, 82, 155, 88, 72, 72, 260,
    210, 220, 145,
  ];
  for (var i = 0; i < Math.min(widths.length, numCols); i++) {
    sheet.setColumnWidth(i + 1, widths[i]);
  }
  if (numRows < 2) {
    return;
  }
  var dataRows = numRows - 1;
  sheet.getRange(2, 6, dataRows, 1).setNumberFormat("#,##0.####");
  sheet.getRange(2, 7, dataRows, 4).setNumberFormat("$#,##0.00");
  sheet.getRange(2, 11, dataRows, 1).setNumberFormat("+0.0%;-0.0%;0.0%");
  sheet.getRange(2, 12, dataRows, 2).setNumberFormat("0.0%");
  sheet.getRange(2, 15, dataRows, 1).setNumberFormat("$#,##0.00");
  sheet.getRange(1, 1, numRows, numCols).createFilter();

  var pnlRange = sheet.getRange(2, 10, dataRows, 2);
  var gateRange = sheet.getRange(2, 14, dataRows, 1);
  var prohRange = sheet.getRange(2, 17, dataRows, 1);

  var rules = [
    SpreadsheetApp.newConditionalFormatRule()
      .whenNumberGreaterThanOrEqualTo(0)
      .setFontColor(THEME.GREEN_FG)
      .setRanges([pnlRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenNumberLessThan(0)
      .setFontColor(THEME.RED_FG)
      .setRanges([pnlRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("GREEN_BUY_ZONE")
      .setBackground(THEME.GREEN_BG)
      .setFontColor(THEME.GREEN_FG)
      .setBold(true)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("GREEN_STARTER")
      .setBackground("#ECFDF5")
      .setFontColor("#047857")
      .setBold(true)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("YELLOW_ANTI_FOMO")
      .setBackground(THEME.AMBER_BG)
      .setFontColor(THEME.AMBER_FG)
      .setBold(true)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("PROFIT_TAKE_TRIM")
      .setBackground("#FFEDD5")
      .setFontColor("#C2410C")
      .setBold(true)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("EXIT_KILL_CRITERIA")
      .setBackground(THEME.RED_BG)
      .setFontColor(THEME.RED_FG)
      .setBold(true)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("CIRCUIT_BREAKER_HOLD")
      .setBackground(THEME.RED_BG)
      .setFontColor(THEME.RED_FG)
      .setBold(true)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("EXIT_REVIEW")
      .setBackground(THEME.RED_BG)
      .setFontColor(THEME.RED_FG)
      .setBold(true)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("Exit / Review")
      .setBackground(THEME.RED_BG)
      .setFontColor(THEME.RED_FG)
      .setBold(true)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("GRAY_DATA_MISSING")
      .setBackground(THEME.GRAY_BG)
      .setFontColor(THEME.GRAY_FG)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("观察暂停")
      .setBackground(THEME.GRAY_BG)
      .setFontColor(THEME.GRAY_FG)
      .setRanges([gateRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextEqualTo("是")
      .setBackground(THEME.RED_BG)
      .setFontColor(THEME.RED_FG)
      .setBold(true)
      .setRanges([prohRange])
      .build(),
  ];
  sheet.setConditionalFormatRules(rules);
}

function formatStrategyBlock_(sheet, key, startRow, numRows) {
  if (numRows < 2) {
    return;
  }
  var dataRows = numRows - 1;
  if (key === "bucket_summary") {
    sheet.getRange(startRow + 1, 2, dataRows, 3).setNumberFormat("0.0%");
  } else if (key === "sleeve_dca") {
    sheet.getRange(startRow + 1, 2, dataRows, 3).setNumberFormat("0.0%");
    sheet.getRange(startRow + 1, 7, dataRows, 2).setNumberFormat("$#,##0.00");
  } else if (key === "index_valuations") {
    sheet.getRange(startRow + 1, 3, dataRows, 1).setNumberFormat("0.00");
    sheet.getRange(startRow + 1, 4, dataRows, 1).setNumberFormat("0.0%");
    sheet.getRange(startRow + 1, 6, dataRows, 1).setNumberFormat("0.00");
    sheet.getRange(startRow + 1, 7, dataRows, 1).setNumberFormat("0.0%");
  } else if (key === "shield_ladder") {
    sheet.getRange(startRow + 1, 3, dataRows, 1).setNumberFormat("0.0%");
  } else if (key === "satellite_watchlist") {
    sheet.getRange(startRow + 1, 4, dataRows, 5).setNumberFormat("$#,##0.00");
    sheet.getRange(startRow + 1, 9, dataRows, 1).setNumberFormat("0.0%");
  }
}

function ovLookup_(key) {
  return 'IFERROR(VLOOKUP("' + key + '",Overview!$A:$B,2,FALSE),"")';
}

function ovLookupNum_(key, fallback) {
  return 'IFERROR(VLOOKUP("' + key + '",Overview!$A:$B,2,FALSE),' + fallback + ")";
}

function buildGoalSimulatorTab_(ss) {
  var sheet = getOrCreateSheet_(ss, TAB_NAMES.GOAL);
  var existingCharts = sheet.getCharts();
  for (var i = 0; i < existingCharts.length; i++) {
    sheet.removeChart(existingCharts[i]);
  }
  sheet.clear();
  sheet.clearConditionalFormatRules();
  ensureSheetSize_(sheet, 56, 8);
  sheet.setHiddenGridlines(true);

  sheet.setColumnWidth(1, 165);
  sheet.setColumnWidth(2, 130);
  sheet.setColumnWidth(3, 130);
  sheet.setColumnWidth(4, 135);
  sheet.setColumnWidth(5, 125);
  sheet.setColumnWidth(6, 125);

  sheet
    .getRange("A1:F1")
    .merge()
    .setValue("🎯 15年 $2M 退休目标交互试算器（改蓝底单元格立即重算）")
    .setBackground(THEME.HEADER_BG)
    .setFontColor(THEME.HEADER_FG)
    .setFontWeight("bold")
    .setFontSize(13)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle");
  sheet.setRowHeight(1, 34);

  // Inputs (rows 2-8)
  sheet.getRange("A2:C2").setValues([["参数（蓝色可改）", "数值", "说明"]]);
  sheet
    .getRange("A2:C2")
    .setBackground("#E2E8F0")
    .setFontWeight("bold")
    .setFontColor(THEME.TEXT);

  var inputs = [
    ["初始本金 (USD)", "=" + ovLookupNum_("total_nlv_usd", 110000), "默认联动最新总净值"],
    ["目标金额 (USD)", 2000000, "默认 $2M 退休目标"],
    ["投资年限 (年)", 15, "可改为 10 / 15 / 18 / 20"],
    ["月定投金额 (USD)", "=" + ovLookupNum_("dca_budget_usd", 1300), "默认联动宪法 DCA 预算"],
    ["月投年递增率", 0.08, "如 8% 表示每年随收入加投"],
    ["基准预期年化", 0.075, "月度复利 APR/12，税前名义"],
  ];
  sheet.getRange("A3:C8").setValues(inputs);
  sheet
    .getRange("B3:B8")
    .setBackground(THEME.INPUT_BG)
    .setFontColor(THEME.INPUT_FG)
    .setFontWeight("bold")
    .setHorizontalAlignment("right");
  sheet.getRange("B3:B4").setNumberFormat("$#,##0");
  sheet.getRange("B5").setNumberFormat("0");
  sheet.getRange("B6").setNumberFormat("$#,##0");
  sheet.getRange("B7:B8").setNumberFormat("0.0%");

  // Summary output card (D2:F8)
  sheet
    .getRange("D2:F2")
    .merge()
    .setValue("基准结果（月度复利）")
    .setBackground("#E2E8F0")
    .setFontWeight("bold")
    .setHorizontalAlignment("center");
  var summaryRows = [
    ["固定月投终值", "=FV(B8/12,B5*12,-B6,-B3)", ""],
    ["距目标缺口/盈余", "=E3-B4", ""],
    ["达标所需月投", "=MAX(0,-PMT(B8/12,B5*12,-B3,B4))", ""],
    ["维持现状达标年数", '=IF(B3>=B4,0,IFERROR(NPER(B8/12,-B6,-B3,B4)/12,"N/A"))', ""],
    ["逐年递增终值", '=IFERROR(VLOOKUP(B5,$A$22:$D$47,4,FALSE),"")', ""],
    ["递增相对固定增量", '=IF(ISNUMBER(E7),E7-E3,"")', ""],
  ];
  sheet.getRange("D3:F8").setValues(summaryRows);
  sheet.getRange("E3:E5").setNumberFormat("$#,##0");
  sheet.getRange("E6").setNumberFormat("0.0");
  sheet.getRange("E7:E8").setNumberFormat("$#,##0");
  sheet.getRange("E3:E8").setFontWeight("bold").setHorizontalAlignment("right");

  // 4-Scenario Matrix (rows 11-16)
  sheet
    .getRange("A11:F11")
    .merge()
    .setValue("四档年化回报情景对照")
    .setBackground(THEME.HEADER_BG)
    .setFontColor(THEME.HEADER_FG)
    .setFontWeight("bold");
  sheet
    .getRange("A12:F12")
    .setValues([["情景", "年化回报", "固定月投终值", "距目标缺口", "达标所需月投", "达标年数"]])
    .setBackground("#E2E8F0")
    .setFontWeight("bold");

  var scenarios = [
    ["保守", 0.062],
    ["基准", 0.075],
    ["进取", 0.095],
    ["历史参考", 0.1165],
  ];
  var scenRows = [];
  for (var s = 0; s < scenarios.length; s++) {
    var r = 13 + s;
    scenRows.push([
      scenarios[s][0],
      scenarios[s][1],
      "=FV(B" + r + "/12,$B$5*12,-$B$6,-$B$3)",
      "=C" + r + "-$B$4",
      "=MAX(0,-PMT(B" + r + "/12,$B$5*12,-$B$3,$B$4))",
      '=IF($B$3>=$B$4,0,IFERROR(NPER(B' + r + '/12,-$B$6,-$B$3,$B$4)/12,"N/A"))',
    ]);
  }
  sheet.getRange("A13:F16").setValues(scenRows);
  sheet.getRange("B13:B16").setNumberFormat("0.00%");
  sheet.getRange("C13:E16").setNumberFormat("$#,##0");
  sheet.getRange("F13:F16").setNumberFormat("0.0");

  // Year 0-25 compounding table (rows 21-47)
  sheet
    .getRange("A20:E20")
    .merge()
    .setValue("逐年复利轨迹（0–25 年）")
    .setBackground(THEME.HEADER_BG)
    .setFontColor(THEME.HEADER_FG)
    .setFontWeight("bold");
  sheet
    .getRange("A21:E21")
    .setValues([["年份", "当年月投", "固定月投余额", "递增月投余额", "目标线"]])
    .setBackground("#E2E8F0")
    .setFontWeight("bold");

  var yrRows = [];
  for (var y = 0; y <= 25; y++) {
    var rowIdx = 22 + y;
    var monthlyFormula =
      y === 0 ? "=$B$6" : "=$B$6*(1+$B$7)^(A" + rowIdx + "-1)";
    var fixedFormula = "=FV($B$8/12,A" + rowIdx + "*12,-$B$6,-$B$3)";
    var stepFormula =
      y === 0
        ? "=$B$3"
        : "=FV($B$8/12,12,-($B$6*(1+$B$7)^(A" + rowIdx + "-1)),-D" + (rowIdx - 1) + ")";
    yrRows.push([y, monthlyFormula, fixedFormula, stepFormula, "=$B$4"]);
  }
  sheet.getRange("A22:E47").setValues(yrRows);
  sheet.getRange("A22:A47").setNumberFormat("0");
  sheet.getRange("B22:E47").setNumberFormat("$#,##0");

  var chart = sheet
    .newChart()
    .setChartType(Charts.ChartType.LINE)
    .addRange(sheet.getRange("A21:A47"))
    .addRange(sheet.getRange("C21:E47"))
    .setMergeStrategy(Charts.ChartMergeStrategy.MERGE_COLUMNS)
    .setNumHeaders(1)
    .setOption("title", "0–25 年资产复利曲线 vs $2M 目标")
    .setOption("legend", { position: "bottom" })
    .setOption("colors", ["#2563EB", "#10B981", "#EF4444"])
    .setOption("width", 780)
    .setOption("height", 320)
    .setPosition(49, 1, 0, 8)
    .build();
  sheet.insertChart(chart);
}

function updateTaxSavingTab_(ss, taxBlocks) {
  var sheet = getOrCreateSheet_(ss, TAB_NAMES.TAX);
  ensureSheetSize_(sheet, 80, 16);

  // Preserve user-edited blue assumption cells B3:B6 across daily refreshes
  var existingB3B6 = null;
  if (sheet.getLastRow() >= 6) {
    var vals = sheet.getRange("B3:B6").getValues();
    var forms = sheet.getRange("B3:B6").getFormulas();
    existingB3B6 = [];
    for (var idx = 0; idx < 4; idx++) {
      var hasCustom = forms[idx][0] !== "" || (vals[idx][0] !== "" && vals[idx][0] !== null);
      existingB3B6.push(hasCustom ? (forms[idx][0] !== "" ? forms[idx][0] : vals[idx][0]) : null);
    }
  }

  // Only clear rows 10+ so header/input cells A1:F9 stay intact (breakApart prevents merge errors)
  var maxRows = sheet.getMaxRows();
  if (maxRows >= 10) {
    var clearRange = sheet.getRange(10, 1, maxRows - 9, sheet.getMaxColumns());
    clearRange.breakApart();
    clearRange.clearContent();
    clearRange.clearFormat();
  }
  sheet.clearConditionalFormatRules();

  sheet.setColumnWidth(1, 145);
  sheet.setColumnWidth(2, 120);
  sheet.setColumnWidth(3, 165);
  sheet.setColumnWidth(4, 155);
  sheet.setColumnWidth(5, 165);
  sheet.setColumnWidth(6, 135);

  sheet
    .getRange("A1:F1")
    .merge()
    .setValue("🧾 Robinhood 年度税务追踪 & 省税行动试算（改蓝底税率/结转额立即重算）")
    .setBackground(THEME.HEADER_BG)
    .setFontColor(THEME.HEADER_FG)
    .setFontWeight("bold")
    .setFontSize(13)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle");
  sheet.setRowHeight(1, 34);

  // Left block: blue editable assumptions (A2:C6)
  sheet
    .getRange("A2:C2")
    .setValues([["假设参数（蓝色可改）", "数值", "说明"]])
    .setBackground("#E2E8F0")
    .setFontWeight("bold")
    .setFontColor(THEME.TEXT);

  var defaults = [
    "=" + ovLookupNum_("tax_st_rate_pct", 0.46),
    "=" + ovLookupNum_("tax_lt_rate_pct", 0.33),
    "=" + ovLookupNum_("tax_carryforward_usd", 0),
    0,
  ];
  var finalB = [];
  for (var b = 0; b < 4; b++) {
    finalB.push([existingB3B6 && existingB3B6[b] !== null ? existingB3B6[b] : defaults[b]]);
  }
  sheet
    .getRange("A3:A6")
    .setValues([
      ["短期资本利得税率 (ST)"],
      ["长期资本利得税率 (LT)"],
      ["上期亏损结转 (USD)"],
      ["他行当年已实现净盈亏"],
    ]);
  sheet.getRange("B3:B6").setValues(finalB);
  sheet
    .getRange("C3:C6")
    .setValues([
      ["联邦+加州综合边际税率"],
      ["持有>1年税率(含加州税)"],
      ["去年 Schedule D 结转"],
      ["手动填 Fidelity 等(+盈/-亏)"],
    ]);
  sheet
    .getRange("B3:B6")
    .setBackground(THEME.INPUT_BG)
    .setFontColor(THEME.INPUT_FG)
    .setFontWeight("bold")
    .setHorizontalAlignment("right");
  sheet.getRange("B3:B4").setNumberFormat("0.0%");
  sheet.getRange("B5:B6").setNumberFormat("$#,##0.00;-$#,##0.00;$0.00");

  // Right block: live summary formulas pulling Overview + B3:B6 (D2:F9)
  sheet
    .getRange("D2:F2")
    .merge()
    .setValue("年度税务与省税实时测算")
    .setBackground("#E2E8F0")
    .setFontWeight("bold")
    .setHorizontalAlignment("center");

  var rhSt = ovLookupNum_("tax_realized_st_usd", 0);
  var rhLt = ovLookupNum_("tax_realized_lt_usd", 0);
  var rhNet = ovLookupNum_("tax_net_realized_usd", 0);
  var rhSells = ovLookupNum_("tax_ytd_sell_proceeds_usd", 0);
  var rhSellCnt = ovLookupNum_("tax_ytd_sell_count", 0);
  var rhLossPool = "ABS(" + ovLookupNum_("tax_unrealized_loss_pool_usd", 0) + ")";
  var netStExpr = "(" + rhSt + "+B6-B5)";
  var totNetExpr = "(" + rhNet + "+B6-B5)";
  var taxableStExpr = "MAX(0," + netStExpr + "+MIN(0," + rhLt + "))";
  var taxableLtExpr = "MAX(0," + rhLt + "+MIN(0," + netStExpr + "))";

  var useStExpr = "MIN(" + rhLossPool + "," + taxableStExpr + ")";
  var useLtExpr = "MIN(MAX(0," + rhLossPool + "-" + taxableStExpr + ")," + taxableLtExpr + ")";
  var useOrdExpr =
    "MIN(MAX(0," +
    rhLossPool +
    "-" +
    taxableStExpr +
    "-" +
    taxableLtExpr +
    "),MAX(0,3000+MIN(0," +
    totNetExpr +
    ")))";

  var summaryRows = [
    ["RH 卖出笔数 / 净额", "=" + rhSellCnt + '&" 笔 / "&TEXT(' + rhSells + ',"$#,##0.00")', ""],
    ["已实现净盈亏(含他行/结转)", "=" + totNetExpr, ""],
    [
      "预计净税负 ($)",
      "=" + taxableStExpr + "*B3+" + taxableLtExpr + "*B4",
      "",
    ],
    ["归零需收割浮亏", "=MAX(0," + totNetExpr + ")", ""],
    ["满额$3K建议收割目标", "=MAX(0," + totNetExpr + "+3000)", ""],
    [
      "最大可省税额 (估算)",
      "=" + useStExpr + "*B3+" + useLtExpr + "*B4+" + useOrdExpr + "*B3",
      "",
    ],
    ["数据完整度状态", "=" + ovLookup_("tax_data_status"), ""],
  ];
  sheet.getRange("E3:F9").breakApart();
  sheet.getRange("D3:F9").setValues(summaryRows);
  for (var sr = 3; sr <= 9; sr++) {
    sheet.getRange(sr, 5, 1, 2).merge();
  }
  sheet.getRange("E4:E8").setNumberFormat("$#,##0.00;-$#,##0.00;$0.00");
  sheet.getRange("E3:E9").setFontWeight("bold").setHorizontalAlignment("right");

  var statusCell = sheet.getRange("E9:F9");
  var cfRules = [
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextContains("待补齐")
      .setBackground(THEME.AMBER_BG)
      .setFontColor(THEME.AMBER_FG)
      .setBold(true)
      .setRanges([statusCell])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenTextEqualTo("完整")
      .setBackground(THEME.GREEN_BG)
      .setFontColor(THEME.GREEN_FG)
      .setBold(true)
      .setRanges([statusCell])
      .build(),
  ];

  // Dynamic stacked tables starting at Row 11
  var sections = [
    { key: "actions", title: "1. 省税行动清单 (Tax Saving To-Do)" },
    { key: "harvest_candidates", title: "2. 可收割浮亏标的 (Robinhood Taxable TLH Candidates)" },
    { key: "approaching_lt", title: "3. 即将满 1 年转长期持仓 (Hold for Long-Term)" },
    { key: "symbol_summaries", title: "4. 分标的年度卖出汇总 (YTD Summary by Symbol)" },
    { key: "ytd_sells", title: "5. 本年 Robinhood 股票卖出明细 (YTD Realized Sells)" },
    { key: "options", title: "6. 本年 Robinhood 期权已实现明细 (Options Realized)" },
    { key: "fifo_drifts", title: "7. FIFO 持仓核对差异 (FIFO vs Snapshot Drift)" },
  ];

  var curRow = 11;
  if (taxBlocks && typeof taxBlocks === "object") {
    for (var s = 0; s < sections.length; s++) {
      var sec = sections[s];
      var rows = taxBlocks[sec.key];
      if (!Array.isArray(rows) || !rows.length) {
        continue;
      }
      var rect = normalizeRect_(rows);
      var numCols = rect[0].length;
      ensureSheetSize_(sheet, curRow + rect.length + 4, numCols);
      sheet
        .getRange(curRow, 1, 1, Math.min(Math.max(numCols, 6), sheet.getMaxColumns()))
        .merge()
        .setValue(sec.title)
        .setBackground("#E2E8F0")
        .setFontColor(THEME.TEXT)
        .setFontWeight("bold");
      curRow += 1;

      sheet.getRange(curRow, 1, rect.length, numCols).setValues(rect);
      sheet
        .getRange(curRow, 1, 1, numCols)
        .setBackground(THEME.HEADER_BG)
        .setFontColor(THEME.HEADER_FG)
        .setFontWeight("bold")
        .setWrap(true);

      if (rect.length >= 2) {
        var dataRows = rect.length - 1;
        var dataStart = curRow + 1;
        if (sec.key === "actions") {
          sheet.getRange(dataStart, 4, dataRows, 1).setNumberFormat("$#,##0.00");
          var prioRange = sheet.getRange(dataStart, 1, dataRows, 1);
          cfRules.push(
            SpreadsheetApp.newConditionalFormatRule()
              .whenTextEqualTo("HIGH")
              .setBackground(THEME.RED_BG)
              .setFontColor(THEME.RED_FG)
              .setBold(true)
              .setRanges([prioRange])
              .build(),
            SpreadsheetApp.newConditionalFormatRule()
              .whenTextEqualTo("MEDIUM")
              .setBackground(THEME.AMBER_BG)
              .setFontColor(THEME.AMBER_FG)
              .setBold(true)
              .setRanges([prioRange])
              .build()
          );
        } else if (sec.key === "harvest_candidates") {
          sheet.getRange(dataStart, 5, dataRows, 1).setNumberFormat("#,##0.####");
          sheet.getRange(dataStart, 6, dataRows, 3).setNumberFormat("$#,##0.00");
          sheet.getRange(dataStart, 9, dataRows, 1).setNumberFormat("0.0%");
          sheet.getRange(dataStart, 11, dataRows, 1).setNumberFormat("$#,##0.00");
          cfRules.push(
            SpreadsheetApp.newConditionalFormatRule()
              .whenTextEqualTo("是")
              .setBackground(THEME.RED_BG)
              .setFontColor(THEME.RED_FG)
              .setBold(true)
              .setRanges([sheet.getRange(dataStart, 4, dataRows, 1)])
              .build(),
            SpreadsheetApp.newConditionalFormatRule()
              .whenTextEqualTo("是")
              .setBackground(THEME.AMBER_BG)
              .setFontColor(THEME.AMBER_FG)
              .setBold(true)
              .setRanges([sheet.getRange(dataStart, 12, dataRows, 1)])
              .build()
          );
        } else if (sec.key === "approaching_lt") {
          sheet.getRange(dataStart, 6, dataRows, 1).setNumberFormat("#,##0.####");
          sheet.getRange(dataStart, 7, dataRows, 4).setNumberFormat("$#,##0.00");
        } else if (sec.key === "symbol_summaries") {
          sheet.getRange(dataStart, 2, dataRows, 1).setNumberFormat("#,##0");
          sheet.getRange(dataStart, 3, dataRows, 1).setNumberFormat("#,##0.####");
          sheet.getRange(dataStart, 4, dataRows, 6).setNumberFormat("$#,##0.00");
          sheet.getRange(dataStart, 10, dataRows, 1).setNumberFormat("#,##0");
        } else if (sec.key === "ytd_sells") {
          sheet.getRange(dataStart, 4, dataRows, 1).setNumberFormat("#,##0.####");
          sheet.getRange(dataStart, 5, dataRows, 8).setNumberFormat("$#,##0.00");
          cfRules.push(
            SpreadsheetApp.newConditionalFormatRule()
              .whenTextContains("是")
              .setBackground(THEME.RED_BG)
              .setFontColor(THEME.RED_FG)
              .setBold(true)
              .setRanges([sheet.getRange(dataStart, 15, dataRows, 1)])
              .build(),
            SpreadsheetApp.newConditionalFormatRule()
              .whenTextContains("疑似")
              .setBackground(THEME.AMBER_BG)
              .setFontColor(THEME.AMBER_FG)
              .setBold(true)
              .setRanges([sheet.getRange(dataStart, 15, dataRows, 1)])
              .build()
          );
        } else if (sec.key === "options") {
          sheet.getRange(dataStart, 7, dataRows, 1).setNumberFormat("#,##0.####");
          sheet.getRange(dataStart, 8, dataRows, 3).setNumberFormat("$#,##0.00");
        } else if (sec.key === "fifo_drifts") {
          sheet.getRange(dataStart, 3, dataRows, 3).setNumberFormat("#,##0.####");
        }
      }
      curRow += rect.length + 2;
    }
  } else {
    sheet
      .getRange(curRow, 1, 1, 6)
      .merge()
      .setValue("等待每日 sync-dashboard 推送最新 Robinhood 税务数据…")
      .setFontColor(THEME.MUTED);
  }

  sheet.setConditionalFormatRules(cfRules);
  sheet.setFrozenRows(1);
}

function addStyledKpiCard_(sheet, startRow, startCol, title, valueFormula, numFmt, subFormula) {
  var titleRange = sheet.getRange(startRow, startCol, 1, 3);
  var valRange = sheet.getRange(startRow + 1, startCol, 1, 3);
  var subRange = sheet.getRange(startRow + 2, startCol, 1, 3);

  titleRange
    .merge()
    .setValue(title)
    .setBackground(THEME.CARD_BG)
    .setFontColor(THEME.MUTED)
    .setFontSize(9)
    .setFontWeight("bold")
    .setHorizontalAlignment("center")
    .setVerticalAlignment("bottom");
  valRange
    .merge()
    .setFormula(valueFormula)
    .setNumberFormat(numFmt)
    .setBackground(THEME.CARD_BG)
    .setFontColor(THEME.TEXT)
    .setFontSize(16)
    .setFontWeight("bold")
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle");
  subRange
    .merge()
    .setFormula(subFormula)
    .setBackground(THEME.CARD_BG)
    .setFontColor(THEME.MUTED)
    .setFontSize(8)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("top")
    .setWrap(true);

  sheet
    .getRange(startRow, startCol, 3, 3)
    .setBorder(true, true, true, true, false, false, THEME.BORDER, SpreadsheetApp.BorderStyle.SOLID);
}

function buildMobileDashboardTab_(ss) {
  var sheet = getOrCreateSheet_(ss, TAB_NAMES.DASHBOARD);
  var existingCharts = sheet.getCharts();
  for (var i = 0; i < existingCharts.length; i++) {
    sheet.removeChart(existingCharts[i]);
  }
  sheet.clear();
  sheet.clearConditionalFormatRules();
  ensureSheetSize_(sheet, 108, 6);
  sheet.setHiddenGridlines(true);

  // Mobile-first vertical A-F narrow layout (~600px total width)
  for (var col = 1; col <= 6; col++) {
    sheet.setColumnWidth(col, 102);
  }
  sheet.getRange("A1:F108").setBackground(THEME.BG);

  // Row 1-2: Header banner
  sheet
    .getRange("A1:F1")
    .merge()
    .setValue("📊 Personal Investment Agent · 每日看板")
    .setBackground(THEME.HEADER_BG)
    .setFontColor(THEME.HEADER_FG)
    .setFontSize(14)
    .setFontWeight("bold")
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle");
  sheet.setRowHeight(1, 38);

  sheet
    .getRange("A2:F2")
    .merge()
    .setFormula(
      '="基准日: "&' +
        ovLookup_("as_of_date") +
        '&"  ·  更新: "&' +
        ovLookup_("updated_at") +
        '&"  ·  P0: "&' +
        ovLookup_("dq_status") +
        '&"  ·  "&' +
        ovLookup_("execution_mode")
    )
    .setBackground(THEME.HEADER_BG)
    .setFontColor("#CBD5E1")
    .setFontSize(8)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle");
  sheet.setRowHeight(2, 20);
  sheet.setRowHeight(3, 8);

  // Hidden same-sheet mirror cell so conditional formatting never references another sheet
  sheet
    .getRange("A3")
    .setFormula("=" + ovLookup_("status_level"))
    .setFontColor(THEME.BG)
    .setFontSize(6);

  // Row 4-5: Status banner (colored dynamically via conditional formatting)
  sheet
    .getRange("A4:F4")
    .merge()
    .setFormula("=" + ovLookup_("status_banner"))
    .setFontSize(11)
    .setFontWeight("bold")
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle")
    .setWrap(true);
  sheet
    .getRange("A5:F5")
    .merge()
    .setFormula("=" + ovLookup_("status_detail"))
    .setFontSize(9)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle")
    .setWrap(true);
  sheet.setRowHeight(4, 28);
  sheet.setRowHeight(5, 28);
  sheet.setRowHeight(6, 10);

  // 2x3 Mobile KPI Cards (Rows 7-18)
  sheet.setRowHeight(7, 19);
  sheet.setRowHeight(8, 30);
  sheet.setRowHeight(9, 22);
  addStyledKpiCard_(
    sheet,
    7,
    1,
    "总净值 (含 401k)",
    "=" + ovLookup_("total_nlv_usd"),
    "$#,##0.00",
    '="可交易 "&TEXT(' +
      ovLookup_("tradable_nlv_usd") +
      ',"$#,##0")&" · 401k "&TEXT(' +
      ovLookup_("k401_nlv_usd") +
      ',"$#,##0")'
  );
  addStyledKpiCard_(
    sheet,
    7,
    4,
    "较上期涨跌",
    "=" + ovLookup_("nlv_delta_usd"),
    "+$#,##0.00;-$#,##0.00;$0.00",
    '="幅度 "&IF(ISNUMBER(' +
      ovLookup_("nlv_delta_pct") +
      '),TEXT(' +
      ovLookup_("nlv_delta_pct") +
      ',"+0.00%;-0.00%"),"N/A")&" vs "&' +
      ovLookup_("prev_as_of_date")
  );
  sheet.setRowHeight(10, 8);

  sheet.setRowHeight(11, 19);
  sheet.setRowHeight(12, 30);
  sheet.setRowHeight(13, 22);
  addStyledKpiCard_(
    sheet,
    11,
    1,
    "总未实现盈亏",
    "=" + ovLookup_("total_unrealized_pnl_usd"),
    "+$#,##0.00;-$#,##0.00;$0.00",
    '="收益率 "&IF(ISNUMBER(' +
      ovLookup_("total_unrealized_pnl_pct") +
      '),TEXT(' +
      ovLookup_("total_unrealized_pnl_pct") +
      ',"+0.0%;-0.0%"),"N/A")'
  );
  addStyledKpiCard_(
    sheet,
    11,
    4,
    "现金 / SGOV 护盾",
    "=" + ovLookup_("total_cash_usd"),
    "$#,##0.00",
    '="实际 "&TEXT(' +
      ovLookup_("shield_actual_pct") +
      ',"0.0%")&" / 目标 "&TEXT(' +
      ovLookup_("shield_target_pct") +
      ',"0.0%")'
  );
  sheet.setRowHeight(14, 8);

  sheet.setRowHeight(15, 19);
  sheet.setRowHeight(16, 30);
  sheet.setRowHeight(17, 22);
  addStyledKpiCard_(
    sheet,
    15,
    1,
    "VOO 距 ATH 回撤",
    "=" + ovLookup_("benchmark_drawdown_ath_pct"),
    "0.00%",
    '="档位: "&' +
      ovLookup_("shield_regime") +
      '&" · HY OAS "&IF(ISNUMBER(' +
      ovLookup_("hy_oas_pct") +
      '),TEXT(' +
      ovLookup_("hy_oas_pct") +
      ',"0.00%"),"N/A")'
  );
  addStyledKpiCard_(
    sheet,
    15,
    4,
    "宽基估值温度计",
    '="SP500 "&' + ovLookup_("sp500_zone") + '&" · NDX "&' + ovLookup_("ndx_zone"),
    "@",
    '="PE分位 "&IF(ISNUMBER(' +
      ovLookup_("sp500_pe_pct") +
      '),TEXT(' +
      ovLookup_("sp500_pe_pct") +
      ',"0%") ,"N/A")&" / "&IF(ISNUMBER(' +
      ovLookup_("ndx_pe_pct") +
      '),TEXT(' +
      ovLookup_("ndx_pe_pct") +
      ',"0%"),"N/A")'
  );
  sheet.setRowHeight(18, 10);

  // Row 19-21: Alerts / Triggers / Staleness / Discipline summary
  sheet
    .getRange("A19:F19")
    .merge()
    .setFormula(
      '="🚨 P1告警: "&' +
        ovLookup_("p1_alert_count") +
        '&"  ·  🔔 复盘触发: "&' +
        ovLookup_("review_trigger_count") +
        '&"  ·  再平衡: "&IF(' +
        ovLookup_("rebalance_needed") +
        '=TRUE,"需检查","正常")'
    )
    .setBackground(THEME.CARD_BG)
    .setFontColor(THEME.TEXT)
    .setFontWeight("bold")
    .setFontSize(9)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle");
  sheet
    .getRange("A20:F20")
    .merge()
    .setFormula(
      '=IF(' +
        ovLookup_("staleness_warning") +
        '<>"","⏰ "&' +
        ovLookup_("staleness_warning") +
        ',"💡 "&' +
        ovLookup_("discipline_note") +
        ")"
    )
    .setBackground(THEME.SUB_BG)
    .setFontColor(THEME.MUTED)
    .setFontSize(8)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle")
    .setWrap(true);
  sheet.setRowHeight(19, 24);
  sheet.setRowHeight(20, 32);
  sheet
    .getRange("A19:F20")
    .setBorder(true, true, true, true, false, false, THEME.BORDER, SpreadsheetApp.BorderStyle.SOLID);

  // Row 21-22: Compact Robinhood Tax Saving summary strip
  sheet
    .getRange("A21:F21")
    .merge()
    .setFormula(
      '="🧾 "&' +
        ovLookup_("tax_year") +
        '&" RH 税务: 卖出 "&' +
        ovLookup_("tax_ytd_sell_count") +
        '&" 笔 ("&TEXT(' +
        ovLookupNum_("tax_ytd_sell_proceeds_usd", 0) +
        ',"$#,##0")&")  ·  净盈亏 "&TEXT(' +
        ovLookupNum_("tax_net_realized_usd", 0) +
        ',"+$#,##0;-$#,##0;$0")&"  ·  距年底 "&' +
        ovLookup_("tax_days_left") +
        '&" 天"'
    )
    .setBackground(THEME.CARD_BG)
    .setFontColor(THEME.TEXT)
    .setFontWeight("bold")
    .setFontSize(9)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle");
  sheet
    .getRange("A22:F22")
    .merge()
    .setFormula(
      '="预计税负 "&TEXT(' +
        ovLookupNum_("tax_est_owed_usd", 0) +
        ',"$#,##0")&" · 最大可省 "&TEXT(' +
        ovLookupNum_("tax_max_potential_saving_usd", 0) +
        ',"$#,##0")&" · 首要行动: "&' +
        ovLookup_("tax_top_action")
    )
    .setBackground(THEME.SUB_BG)
    .setFontColor(THEME.MUTED)
    .setFontSize(8)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle")
    .setWrap(true);
  sheet.setRowHeight(21, 24);
  sheet.setRowHeight(22, 28);
  sheet.setRowHeight(23, 8);
  sheet
    .getRange("A21:F22")
    .setBorder(true, true, true, true, false, false, THEME.BORDER, SpreadsheetApp.BorderStyle.SOLID);

  // Conditional formatting on status banner A4:F5 (uses same-sheet mirror cell $A$3)
  var bannerRange = sheet.getRange("A4:F5");
  var statusRules = [
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=$A$3="NORMAL"')
      .setBackground(THEME.GREEN_BG)
      .setFontColor(THEME.GREEN_FG)
      .setRanges([bannerRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=$A$3="ATTENTION"')
      .setBackground(THEME.AMBER_BG)
      .setFontColor(THEME.AMBER_FG)
      .setRanges([bannerRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=$A$3="SHIELD_DEPLOY"')
      .setBackground(THEME.RED_BG)
      .setFontColor(THEME.RED_FG)
      .setRanges([bannerRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=$A$3="P0_BLOCKED"')
      .setBackground(THEME.RED_BG)
      .setFontColor(THEME.RED_FG)
      .setRanges([bannerRange])
      .build(),
    SpreadsheetApp.newConditionalFormatRule()
      .whenFormulaSatisfied('=$A$3="OBSERVATION"')
      .setBackground(THEME.GRAY_BG)
      .setFontColor(THEME.GRAY_FG)
      .setRanges([bannerRange])
      .build(),
  ];
  sheet.setConditionalFormatRules(statusRules);

  // 5 stacked full-width native charts (width ~592px matching A-F)
  var histSheet = getOrCreateSheet_(ss, TAB_NAMES.HISTORY);
  var stratSheet = getOrCreateSheet_(ss, TAB_NAMES.STRATEGY);
  var acctSheet = getOrCreateSheet_(ss, TAB_NAMES.ACCOUNTS);
  ensureSheetSize_(histSheet, 500, HISTORY_HEADER.length);
  ensureSheetSize_(stratSheet, 60, 10);
  ensureSheetSize_(acctSheet, 30, 10);
  var chartW = 592;
  var chartH = 265;

  // Chart 1: Total NLV & Tradable NLV Trend
  sheet.insertChart(
    sheet
      .newChart()
      .setChartType(Charts.ChartType.LINE)
      .addRange(histSheet.getRange("A1:C500"))
      .setNumHeaders(1)
      .setOption("title", "1. 历史净值趋势（总净值 vs 可交易净值）")
      .setOption("legend", { position: "bottom" })
      .setOption("colors", ["#2563EB", "#10B981"])
      .setOption("curveType", "none")
      .setOption("width", chartW)
      .setOption("height", chartH)
      .setPosition(25, 1, 8, 4)
      .build()
  );

  // Chart 2: Portfolio Drawdown Area Chart
  sheet.insertChart(
    sheet
      .newChart()
      .setChartType(Charts.ChartType.AREA)
      .addRange(histSheet.getRange("A1:A500"))
      .addRange(histSheet.getRange("G1:G500"))
      .setMergeStrategy(Charts.ChartMergeStrategy.MERGE_COLUMNS)
      .setNumHeaders(1)
      .setOption("title", "2. 组合历史回撤 (%)")
      .setOption("legend", { position: "none" })
      .setOption("colors", ["#DC2626"])
      .setOption("width", chartW)
      .setOption("height", 230)
      .setPosition(39, 1, 8, 4)
      .build()
  );

  // Chart 3: 80/5/15 Bucket Actual vs Target
  sheet.insertChart(
    sheet
      .newChart()
      .setChartType(Charts.ChartType.COLUMN)
      .addRange(stratSheet.getRange("A1:C5"))
      .setNumHeaders(1)
      .setOption("title", "3. 资产结构：实际占比 vs 目标占比 (80/5/15)")
      .setOption("legend", { position: "bottom" })
      .setOption("colors", ["#2563EB", "#94A3B8"])
      .setOption("width", chartW)
      .setOption("height", chartH)
      .setPosition(51, 1, 8, 4)
      .build()
  );

  // Chart 4: Core ETF / Sleeve Actual vs Target
  sheet.insertChart(
    sheet
      .newChart()
      .setChartType(Charts.ChartType.COLUMN)
      .addRange(stratSheet.getRange("A7:C14"))
      .setNumHeaders(1)
      .setOption("title", "4. 细分 Sleeve / Core ETF 实配 vs 目标")
      .setOption("legend", { position: "bottom" })
      .setOption("colors", ["#10B981", "#CBD5E1"])
      .setOption("width", chartW)
      .setOption("height", chartH)
      .setPosition(65, 1, 8, 4)
      .build()
  );

  // Chart 5: Per-Account NLV Breakdown
  sheet.insertChart(
    sheet
      .newChart()
      .setChartType(Charts.ChartType.PIE)
      .addRange(acctSheet.getRange("A1:B15"))
      .setNumHeaders(1)
      .setOption("title", "5. 分账户净值占比")
      .setOption("pieHole", 0.42)
      .setOption("legend", { position: "right" })
      .setOption("width", chartW)
      .setOption("height", chartH)
      .setPosition(79, 1, 8, 4)
      .build()
  );

  sheet
    .getRange("A94:F94")
    .merge()
    .setValue(
      "完整持仓见 Holdings · 税务试算见 Tax_Saving · 退休目标见 Goal_Simulator · 纪律告警见 Strategy_Signals"
    )
    .setBackground(THEME.CARD_BG)
    .setFontColor(THEME.MUTED)
    .setFontSize(8)
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle")
    .setWrap(true);
  sheet.setRowHeight(94, 26);
}

function setupDashboard() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var ordered = [
    TAB_NAMES.DASHBOARD,
    TAB_NAMES.HOLDINGS,
    TAB_NAMES.ACCOUNTS,
    TAB_NAMES.STRATEGY,
    TAB_NAMES.HISTORY,
    TAB_NAMES.GOAL,
    TAB_NAMES.TAX,
    TAB_NAMES.OVERVIEW,
  ];
  for (var i = 0; i < ordered.length; i++) {
    getOrCreateSheet_(ss, ordered[i]);
  }

  // Ensure History_NLV has header row before charts bind
  var histSheet = ss.getSheetByName(TAB_NAMES.HISTORY);
  if (histSheet.getLastRow() === 0) {
    histSheet.getRange(1, 1, 1, HISTORY_HEADER.length).setValues([HISTORY_HEADER]);
    styleHeaderRow_(histSheet, HISTORY_HEADER.length);
  }

  buildGoalSimulatorTab_(ss);
  var taxSheet = ss.getSheetByName(TAB_NAMES.TAX);
  if (!taxSheet || taxSheet.getLastRow() === 0) {
    updateTaxSavingTab_(ss, null);
  }
  buildMobileDashboardTab_(ss);

  // Move tabs into clean order without deleting any user-created tabs
  for (var j = 0; j < ordered.length; j++) {
    var sh = ss.getSheetByName(ordered[j]);
    ss.setActiveSheet(sh);
    ss.moveActiveSheet(j + 1);
  }
  ss.setActiveSheet(ss.getSheetByName(TAB_NAMES.DASHBOARD));
}
