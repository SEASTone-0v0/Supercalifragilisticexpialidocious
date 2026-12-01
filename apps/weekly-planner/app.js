/* 周计划 低保真原型 —— app.js */
/* 分节：数据模型 / IndexedDB 适配 / 计算规则 / 导出 / 渲染 / 事件绑定 */

/* ===== 1. 数据模型 ===== */
var DAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
var DAY_DATES = ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22"];
var STATUS_OPTIONS = ["未安排", "进行中", "完成", "受阻"];
var CAPACITY_MIN = 360;   // 每日弹性容量 6h
var SNAP_MIN = 30;        // 30 分钟吸附
var BUFFER_MIN = 15;      // 期望最小缓冲 15 分钟
var DAY_START = 480;      // 08:00
var DAY_END = 1200;       // 20:00
var SLOT_H = 28;          // 每 30 分钟像素高

var state = null;         // { version, week, goals, tasks, blocks, dailyStatus, review }
var storageMode = "idb";  // "idb" | "memory"
var currentDay = 0;       // 窄屏当前查看的天
var dragState = null;
var suppressClick = false;
var toastTimer = null;
var uidCounter = 0;

function pad2(n) { return (n < 10 ? "0" : "") + n; }
function fmtMin(min) { return pad2(Math.floor(min / 60)) + ":" + pad2(min % 60); }
function fmtH(min) { return String(min / 60) + "h"; }
function parseTime(s) {
  if (!s) return -1;
  var parts = s.split(":");
  if (parts.length !== 2) return -1;
  var h = Number(parts[0]); var m = Number(parts[1]);
  if (isNaN(h) || isNaN(m)) return -1;
  return h * 60 + m;
}
function uid(prefix) {
  uidCounter += 1;
  return prefix + "-" + Date.now().toString(36) + "-" + uidCounter;
}
function escapeHtml(s) {
  return String(s)
    .split("&").join("&amp;")
    .split("<").join("&lt;")
    .split(">").join("&gt;")
    .split('"').join("&quot;")
    .split("'").join("&#39;");
}
function findGoal(id) {
  for (var i = 0; i < state.goals.length; i++) if (state.goals[i].id === id) return state.goals[i];
  return null;
}
function findBlock(id) {
  for (var i = 0; i < state.blocks.length; i++) if (state.blocks[i].id === id) return state.blocks[i];
  return null;
}

function buildSeedState() {
  var goals = [
    { id: "g1", title: "完成演示周原型" },
    { id: "g2", title: "整理周复盘" }
  ];
  var tasks = [
    { id: "t1", goalId: "g1", title: "需求梳理", hours: 2 },
    { id: "t2", goalId: "g1", title: "原型制作", hours: 3 },
    { id: "t3", goalId: "g1", title: "验收整理", hours: 2 },
    { id: "t4", goalId: "g1", title: "方案设计", hours: 1.5 },
    { id: "t5", goalId: "g1", title: "团队例会", hours: 1 },
    { id: "t6", goalId: "g2", title: "周复盘初稿", hours: 1 }
  ];
  var blocks = [
    { id: "b1", taskId: "t1", title: "需求梳理", dayIndex: 0, startMin: 540, endMin: 660, fixed: false },
    { id: "b2", taskId: "t2", title: "原型制作", dayIndex: 0, startMin: 780, endMin: 960, fixed: false },
    { id: "b3", taskId: "t3", title: "验收整理", dayIndex: 0, startMin: 960, endMin: 1080, fixed: false },
    { id: "b4", taskId: "t4", title: "方案设计", dayIndex: 1, startMin: 540, endMin: 630, fixed: false },
    { id: "b5", taskId: "t5", title: "团队例会", dayIndex: 1, startMin: 600, endMin: 660, fixed: true },
    { id: "b6", taskId: "t6", title: "周复盘初稿", dayIndex: 2, startMin: 840, endMin: 900, fixed: false }
  ];
  var dailyStatus = {};
  for (var d = 0; d < 7; d++) dailyStatus[String(d)] = "未安排";
  dailyStatus["0"] = "进行中";
  return {
    version: "1.0",
    week: { start: "2026-11-16", end: "2026-11-22", tz: "Asia/Shanghai" },
    goals: goals,
    tasks: tasks,
    blocks: blocks,
    dailyStatus: dailyStatus,
    review: { progress: "", deviation: "", improve: "" }
  };
}

/* ===== 2. IndexedDB 适配 ===== */
var DB_NAME = "weekly-planner";
var DB_VERSION = 1;
var STORE = "state";

function isIdbForcedUnavailable() {
  try { return window.location.search.indexOf("idb=unavailable") !== -1; } catch (e) { return false; }
}
function openDb() {
  return new Promise(function (resolve, reject) {
    var req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = function (e) {
      var db = e.target.result;
      if (!db.objectStoreNames.contains(STORE)) db.createObjectStore(STORE);
    };
    req.onsuccess = function (e) { resolve(e.target.result); };
    req.onerror = function (e) { reject(e.target.error || new Error("IndexedDB open failed")); };
  });
}
function loadState() {
  return new Promise(function (resolve, reject) {
    openDb().then(function (db) {
      var tx = db.transaction(STORE, "readonly");
      var get = tx.objectStore(STORE).get("state");
      get.onsuccess = function () { db.close(); resolve(get.result || null); };
      get.onerror = function () { db.close(); reject(get.error); };
    }).catch(reject);
  });
}
function saveState() {
  if (storageMode === "memory") return Promise.resolve();
  return new Promise(function (resolve, reject) {
    openDb().then(function (db) {
      var tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).put(state, "state");
      tx.oncomplete = function () { db.close(); resolve(); };
      tx.onerror = function () { db.close(); reject(tx.error); };
    }).catch(reject);
  });
}
function persist() {
  if (storageMode === "memory") return;
  saveState().then(function () {}).catch(function (err) {
    toast("保存失败：" + (err && err.message ? err.message : "未知错误"), "error");
  });
}
function showStorageNotice(msg, isWarn) {
  var el = document.getElementById("storage-notice");
  el.textContent = msg;
  el.classList.add("visible");
  if (isWarn) el.classList.add("warn"); else el.classList.remove("warn");
}
function initStorage() {
  if (isIdbForcedUnavailable()) {
    storageMode = "memory";
    state = buildSeedState();
    showStorageNotice("已通过 ?idb=unavailable 模拟 IndexedDB 不可用，降级为内存存储（刷新后不保留）。", true);
    return Promise.resolve();
  }
  if (typeof indexedDB === "undefined" || !window.indexedDB) {
    storageMode = "memory";
    state = buildSeedState();
    showStorageNotice("当前环境不支持 IndexedDB，降级为内存存储（刷新后不保留），未进行持久化。", true);
    return Promise.resolve();
  }
  return loadState().then(function (saved) {
    if (saved) {
      state = saved;
      showStorageNotice("已从本地 IndexedDB 恢复数据。", false);
    } else {
      state = buildSeedState();
      showStorageNotice("已载入合成示例（IndexedDB 持久化可用）。", false);
      return saveState();
    }
  }).catch(function (err) {
    storageMode = "memory";
    state = buildSeedState();
    showStorageNotice("IndexedDB 不可用（" + (err && err.message ? err.message : "未知错误") + "），降级为内存存储（刷新后不保留），未进行持久化。", true);
  });
}

/* ===== 3. 计算规则 ===== */
function flexibleMinutes(dayIndex) {
  var sum = 0;
  for (var i = 0; i < state.blocks.length; i++) {
    var b = state.blocks[i];
    if (b.dayIndex === dayIndex && !b.fixed) sum += (b.endMin - b.startMin);
  }
  return sum;
}
function snap(value) { return Math.round(value / SNAP_MIN) * SNAP_MIN; }
function computeDayHints(dayIndex) {
  var flex = flexibleMinutes(dayIndex);
  var over = Math.max(0, flex - CAPACITY_MIN);
  var dayBlocks = [];
  for (var i = 0; i < state.blocks.length; i++) if (state.blocks[i].dayIndex === dayIndex) dayBlocks.push(state.blocks[i]);
  dayBlocks.sort(function (a, b) { return a.startMin - b.startMin; });
  var conflicts = [];
  for (var x = 0; x < dayBlocks.length; x++) {
    for (var y = x + 1; y < dayBlocks.length; y++) {
      var A = dayBlocks[x]; var B = dayBlocks[y];
      if (A.startMin < B.endMin && B.startMin < A.endMin) {
        var overlapMin = Math.min(A.endMin, B.endMin) - Math.max(A.startMin, B.startMin);
        conflicts.push({ a: A, b: B, overlapMin: overlapMin });
      }
    }
  }
  var buffers = [];
  for (var k = 0; k < dayBlocks.length - 1; k++) {
    var a = dayBlocks[k]; var b = dayBlocks[k + 1];
    var gap = b.startMin - a.endMin;
    if (gap >= 0 && gap < BUFFER_MIN) buffers.push({ a: a, b: b, gap: gap });
  }
  return { flex: flex, over: over, conflicts: conflicts, buffers: buffers };
}
function tryMoveBlock(blockId, newDayIndex, newStartMin) {
  var block = findBlock(blockId);
  if (!block) return { ok: false, reason: "未找到时间块" };
  if (block.fixed) return { ok: false, reason: "固定事项不可拖动" };
  var snapped = snap(newStartMin);
  var span = block.endMin - block.startMin;
  var newEnd = snapped + span;
  if (snapped < DAY_START || newEnd > DAY_END) return { ok: false, reason: "超出 08:00–20:00 可排程范围" };
  for (var i = 0; i < state.blocks.length; i++) {
    var other = state.blocks[i];
    if (other.id === block.id) continue;
    if (other.dayIndex === newDayIndex && other.fixed) {
      if (snapped < other.endMin && other.startMin < newEnd) return { ok: false, reason: "不可覆盖固定事项：" + other.title };
    }
  }
  block.dayIndex = newDayIndex;
  block.startMin = snapped;
  block.endMin = newEnd;
  return { ok: true };
}
function blocksOverlapFixed(dayIndex, start, end, excludeId) {
  for (var i = 0; i < state.blocks.length; i++) {
    var other = state.blocks[i];
    if (other.id === excludeId) continue;
    if (other.dayIndex === dayIndex && other.fixed) {
      if (start < other.endMin && other.startMin < end) return other;
    }
  }
  return null;
}

/* ===== 4. 导出 ===== */
function download(filename, text, mime) {
  var blob = new Blob([text], { type: mime });
  var url = URL.createObjectURL(blob);
  var a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
}
function downloadJson() {
  var json = JSON.stringify(state, null, 2);
  download("weekly-plan.json", json, "application/json;charset=utf-8");
  toast("已导出 JSON（本地下载）", "success");
}
function icsEscape(s) {
  var bs = String.fromCharCode(92);
  s = String(s);
  s = s.split(bs).join(bs + bs);
  s = s.split(";").join(bs + ";");
  s = s.split(",").join(bs + ",");
  s = s.split(String.fromCharCode(13)).join("");
  s = s.split(String.fromCharCode(10)).join(bs + "n");
  return s;
}
function utf8ByteLength(s) {
  var bytes = 0;
  for (var i = 0; i < s.length; i++) {
    var c = s.charCodeAt(i);
    if (c < 0x80) bytes += 1;
    else if (c < 0x800) bytes += 2;
    else bytes += 3;
  }
  return bytes;
}
function foldLine(line) {
  var CRLF = String.fromCharCode(13, 10);
  var out = "";
  var limit = 75;
  while (utf8ByteLength(line) > limit) {
    var cut = 0, bytes = 0;
    while (cut < line.length) {
      var cl = utf8ByteLength(line.charAt(cut));
      if (bytes + cl > limit) break;
      bytes += cl; cut += 1;
    }
    if (cut === 0) cut = 1;
    out += line.slice(0, cut) + CRLF;
    line = " " + line.slice(cut);
    limit = 74;
  }
  out += line + CRLF;
  return out;
}
function icsLocal(dateStr, min) {
  return dateStr.split("-").join("") + "T" + pad2(Math.floor(min / 60)) + pad2(min % 60) + "00";
}
function buildIcs() {
  var lines = [];
  lines.push("BEGIN:VCALENDAR");
  lines.push("VERSION:2.0");
  lines.push("PRODID:-//WeeklyPlanner//LowFiPrototype//CN");
  lines.push("CALSCALE:GREGORIAN");
  lines.push("BEGIN:VTIMEZONE");
  lines.push("TZID:Asia/Shanghai");
  lines.push("BEGIN:STANDARD");
  lines.push("DTSTART:19700101T000000");
  lines.push("TZOFFSETFROM:+0800");
  lines.push("TZOFFSETTO:+0800");
  lines.push("TZNAME:CST");
  lines.push("END:STANDARD");
  lines.push("END:VTIMEZONE");
  for (var i = 0; i < state.blocks.length; i++) {
    var b = state.blocks[i];
    lines.push("BEGIN:VEVENT");
    lines.push("UID:" + b.id + "@weekly-planner.local");
    lines.push("DTSTAMP:20261115T120000Z");
    lines.push("DTSTART;TZID=Asia/Shanghai:" + icsLocal(DAY_DATES[b.dayIndex], b.startMin));
    lines.push("DTEND;TZID=Asia/Shanghai:" + icsLocal(DAY_DATES[b.dayIndex], b.endMin));
    lines.push("SUMMARY:" + icsEscape(b.title));
    if (b.fixed) lines.push("STATUS:CONFIRMED");
    lines.push("END:VEVENT");
  }
  lines.push("END:VCALENDAR");
  var body = "";
  for (var j = 0; j < lines.length; j++) body += foldLine(lines[j]);
  return body;
}
function downloadIcs() {
  var ics = buildIcs();
  download("weekly-plan.ics", ics, "text/calendar;charset=utf-8");
  toast("已导出 ICS（本地下载）", "success");
}

/* ===== 5. 渲染 ===== */
function renderAll() {
  document.getElementById("week-range").textContent = "2026-11-16 至 2026-11-22 · Asia/Shanghai";
  populateSelects();
  renderGoals();
  renderTasks();
  renderCalendar();
  renderHints();
  renderDailyStatus();
  renderReview();
  renderDaySelector();
  bindListDeletes();
}
function populateSelects() {
  var gHtml = '<option value="">（无）</option>';
  for (var i = 0; i < state.goals.length; i++) gHtml += '<option value="' + state.goals[i].id + '">' + escapeHtml(state.goals[i].title) + '</option>';
  document.getElementById("task-goal").innerHTML = gHtml;
  var dHtml = "";
  for (var d = 0; d < 7; d++) dHtml += '<option value="' + d + '">' + DAYS[d] + '</option>';
  document.getElementById("block-day").innerHTML = dHtml;
  document.getElementById("edit-day").innerHTML = dHtml;
  var tHtml = '<option value="">（无）</option>';
  for (var t = 0; t < state.tasks.length; t++) tHtml += '<option value="' + state.tasks[t].id + '">' + escapeHtml(state.tasks[t].title) + '</option>';
  document.getElementById("block-task").innerHTML = tHtml;
}
function renderGoals() {
  var list = document.getElementById("goal-list");
  if (state.goals.length === 0) { list.innerHTML = '<li class="empty">暂无目标</li>'; return; }
  var html = "";
  for (var i = 0; i < state.goals.length; i++) {
    var g = state.goals[i];
    html += '<li><span class="item-title">' + escapeHtml(g.title) + '</span><button type="button" class="del" data-del-goal="' + g.id + '">删除</button></li>';
  }
  list.innerHTML = html;
}
function renderTasks() {
  var list = document.getElementById("task-list");
  if (state.tasks.length === 0) { list.innerHTML = '<li class="empty">暂无任务</li>'; return; }
  var html = "";
  for (var i = 0; i < state.tasks.length; i++) {
    var t = state.tasks[i];
    var g = findGoal(t.goalId);
    html += '<li><span class="item-title">' + escapeHtml(t.title) + '</span><span class="item-meta">' + fmtH(Math.round(t.hours * 60)) + ' · ' + escapeHtml(g ? g.title : "无目标") + '</span><button type="button" class="del" data-del-task="' + t.id + '">删除</button></li>';
  }
  list.innerHTML = html;
}
function buildDayColumn(d) {
  var blocks = [];
  for (var i = 0; i < state.blocks.length; i++) if (state.blocks[i].dayIndex === d) blocks.push(state.blocks[i]);
  blocks.sort(function (a, b) { return a.startMin - b.startMin; });
  var flex = flexibleMinutes(d);
  var over = flex > CAPACITY_MIN;
  var slotsHtml = "";
  for (var t = DAY_START; t <= DAY_END; t += 60) {
    var top = ((t - DAY_START) / SNAP_MIN) * SLOT_H;
    slotsHtml += '<div class="hour-line" style="top:' + top + 'px"></div><div class="hour-label" style="top:' + top + 'px">' + fmtMin(t) + '</div>';
  }
  var blocksHtml = "";
  for (var b = 0; b < blocks.length; b++) {
    var bl = blocks[b];
    var bTop = ((bl.startMin - DAY_START) / SNAP_MIN) * SLOT_H;
    var bHeight = ((bl.endMin - bl.startMin) / SNAP_MIN) * SLOT_H;
    var cls = "block " + (bl.fixed ? "fixed" : "flexible");
    blocksHtml += '<div class="' + cls + '" data-block-id="' + bl.id + '" style="top:' + bTop + 'px;height:' + bHeight + 'px">'
      + '<span class="lock">' + (bl.fixed ? "🔒 " : "") + '</span>'
      + '<span class="block-title">' + escapeHtml(bl.title) + '</span>'
      + '<span class="block-time">' + fmtMin(bl.startMin) + "–" + fmtMin(bl.endMin) + '</span>'
      + (bl.fixed ? "" : '<button type="button" class="edit-btn" data-edit-id="' + bl.id + '">编辑</button>')
      + '</div>';
  }
  return '<div class="day-column' + (d === currentDay ? " active" : "") + '" data-day="' + d + '">'
    + '<div class="day-head"><span class="day-name">' + DAYS[d] + '</span><span class="day-date">' + DAY_DATES[d].slice(5) + '</span><span class="cap-badge' + (over ? " over" : "") + '">' + fmtH(flex) + '/6h</span></div>'
    + '<div class="day-slots" style="height:' + (((DAY_END - DAY_START) / SNAP_MIN) * SLOT_H) + 'px">' + slotsHtml + blocksHtml + '</div>'
    + '</div>';
}
function renderCalendar() {
  var grid = document.getElementById("calendar-grid");
  var html = "";
  for (var d = 0; d < 7; d++) html += buildDayColumn(d);
  grid.innerHTML = html;
  var blockEls = grid.querySelectorAll(".block");
  for (var i = 0; i < blockEls.length; i++) {
    (function (el) {
      var id = el.getAttribute("data-block-id");
      var b = findBlock(id);
      if (!b) return;
      if (b.fixed) {
        el.addEventListener("click", function () { toast("固定事项已锁定，不可编辑、拖动或覆盖。", "warn"); });
      } else {
        el.setAttribute("draggable", "true");
        el.addEventListener("dragstart", function (e) { onBlockDragStart(e, b); });
        el.addEventListener("dragend", function () { blockDragEnd(); });
        el.addEventListener("click", function () { blockClick(b); });
      }
    })(blockEls[i]);
  }
  var editBtns = grid.querySelectorAll(".edit-btn");
  for (var k = 0; k < editBtns.length; k++) {
    (function (btn) {
      btn.addEventListener("click", function (e) { e.stopPropagation(); openBlockEdit(btn.getAttribute("data-edit-id")); });
    })(editBtns[k]);
  }
  var cols = grid.querySelectorAll(".day-column");
  for (var j = 0; j < cols.length; j++) {
    (function (col) {
      var day = Number(col.getAttribute("data-day"));
      col.addEventListener("dragover", function (e) { onDayDragOver(e, day); });
      col.addEventListener("dragleave", function (e) { onDayDragLeave(e); });
      col.addEventListener("drop", function (e) { onDayDrop(e, day); });
    })(cols[j]);
  }
}
function renderHints() {
  var summaryEl = document.getElementById("hints-summary");
  var hintsEl = document.getElementById("hints");
  var overDays = 0, conflictCount = 0, bufferCount = 0;
  var html = "";
  for (var d = 0; d < 7; d++) {
    var h = computeDayHints(d);
    if (h.over > 0) overDays++;
    conflictCount += h.conflicts.length;
    bufferCount += h.buffers.length;
    html += '<div class="hint-card"><div class="hint-day">' + DAYS[d] + ' <span class="cap">弹性 ' + fmtH(h.flex) + ' / 6h</span></div>';
    if (h.over > 0) html += '<p class="hint warn">超容量 ' + fmtH(h.over) + '</p>';
    for (var c = 0; c < h.conflicts.length; c++) html += '<p class="hint error">冲突：' + escapeHtml(h.conflicts[c].a.title) + ' 与 ' + escapeHtml(h.conflicts[c].b.title) + ' 冲突 ' + h.conflicts[c].overlapMin + ' 分钟</p>';
    for (var b = 0; b < h.buffers.length; b++) html += '<p class="hint buffer">缓冲不足：' + escapeHtml(h.buffers[b].a.title) + ' 与 ' + escapeHtml(h.buffers[b].b.title) + ' 间隔 ' + h.buffers[b].gap + ' 分钟（期望≥15）</p>';
    if (h.over === 0 && h.conflicts.length === 0 && h.buffers.length === 0) html += '<p class="hint ok">无提示</p>';
    html += '</div>';
  }
  hintsEl.innerHTML = html;
  summaryEl.innerHTML = '本周：弹性超容量 ' + overDays + ' 天 · 事件冲突 ' + conflictCount + ' 处 · 缓冲不足 ' + bufferCount + ' 处';
}
function renderDailyStatus() {
  var wrap = document.getElementById("daily-status");
  var html = "";
  for (var d = 0; d < 7; d++) {
    var cur = state.dailyStatus[String(d)] || "未安排";
    html += '<div class="status-card"><span class="day-name">' + DAYS[d] + '</span><select data-status-day="' + d + '">';
    for (var s = 0; s < STATUS_OPTIONS.length; s++) html += '<option value="' + STATUS_OPTIONS[s] + '"' + (STATUS_OPTIONS[s] === cur ? " selected" : "") + '>' + STATUS_OPTIONS[s] + '</option>';
    html += '</select></div>';
  }
  wrap.innerHTML = html;
  var selects = wrap.querySelectorAll("select");
  for (var j = 0; j < selects.length; j++) {
    (function (sel) {
      sel.addEventListener("change", function () {
        var day = Number(sel.getAttribute("data-status-day"));
        state.dailyStatus[String(day)] = sel.value;
        persist();
        toast("已保存 " + DAYS[day] + " 状态：" + sel.value, "success");
      });
    })(selects[j]);
  }
}
function renderReview() {
  document.getElementById("review-progress").value = state.review.progress || "";
  document.getElementById("review-deviation").value = state.review.deviation || "";
  document.getElementById("review-improve").value = state.review.improve || "";
}
function renderDaySelector() {
  var sel = document.getElementById("day-selector");
  var html = "";
  for (var d = 0; d < 7; d++) html += '<button type="button" class="day-tab' + (d === currentDay ? " active" : "") + '" data-select-day="' + d + '">' + DAYS[d] + '</button>';
  sel.innerHTML = html;
  var btns = sel.querySelectorAll("button");
  for (var i = 0; i < btns.length; i++) {
    (function (btn) {
      btn.addEventListener("click", function () { selectDay(Number(btn.getAttribute("data-select-day"))); });
    })(btns[i]);
  }
}
function selectDay(d) {
  currentDay = d;
  var cols = document.querySelectorAll(".day-column");
  for (var i = 0; i < cols.length; i++) {
    var day = Number(cols[i].getAttribute("data-day"));
    if (day === d) cols[i].classList.add("active"); else cols[i].classList.remove("active");
  }
  var tabs = document.querySelectorAll(".day-tab");
  for (var j = 0; j < tabs.length; j++) {
    var td = Number(tabs[j].getAttribute("data-select-day"));
    if (td === d) tabs[j].classList.add("active"); else tabs[j].classList.remove("active");
  }
}
function bindListDeletes() {
  var goalBtns = document.querySelectorAll("[data-del-goal]");
  for (var i = 0; i < goalBtns.length; i++) {
    (function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-del-goal");
        state.goals = state.goals.filter(function (g) { return g.id !== id; });
        persist(); renderAll();
      });
    })(goalBtns[i]);
  }
  var taskBtns = document.querySelectorAll("[data-del-task]");
  for (var j = 0; j < taskBtns.length; j++) {
    (function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-del-task");
        state.tasks = state.tasks.filter(function (t) { return t.id !== id; });
        persist(); renderAll();
      });
    })(taskBtns[j]);
  }
}
function toast(msg, type) {
  var el = document.getElementById("toast");
  el.textContent = msg;
  el.className = "toast show " + (type || "info");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(function () { el.className = "toast"; }, 3000);
}

/* ===== 6. 事件绑定 ===== */
function addGoal() {
  var title = document.getElementById("goal-title").value.trim();
  if (!title) { toast("请输入周目标", "error"); return; }
  if (title.length > 120) { toast("目标标题不能超过 120 字符", "error"); return; }
  state.goals.push({ id: uid("g"), title: title });
  document.getElementById("goal-title").value = "";
  persist(); renderAll(); toast("已添加目标", "success");
}
function addTask() {
  var title = document.getElementById("task-title").value.trim();
  var hours = Number(document.getElementById("task-hours").value);
  var goalId = document.getElementById("task-goal").value;
  if (!title) { toast("请输入任务标题", "error"); return; }
  if (title.length > 80) { toast("任务标题不能超过 80 字符", "error"); return; }
  if (!isFinite(hours) || hours < 0.5 || hours > 8 || Math.abs(hours * 2 - Math.round(hours * 2)) > 1e-9) { toast("预估小时须为 0.5–8 且为 0.5 的整数倍", "error"); return; }
  state.tasks.push({ id: uid("t"), goalId: goalId, title: title, hours: hours });
  document.getElementById("task-title").value = "";
  persist(); renderAll(); toast("已添加任务", "success");
}
function addBlock() {
  var title = document.getElementById("block-title").value.trim();
  var dayIndex = Number(document.getElementById("block-day").value);
  var startMin = parseTime(document.getElementById("block-start").value);
  var duration = Number(document.getElementById("block-duration").value);
  var taskId = document.getElementById("block-task").value;
  if (!title) { toast("请输入时间块标题", "error"); return; }
  if (startMin < 0) { toast("请选择开始时间", "error"); return; }
  if (startMin % 30 !== 0) { toast("时间必须按 30 分钟吸附", "error"); return; }
  if (!isFinite(duration) || duration < 30 || duration % 30 !== 0) { toast("时长须为至少 30 分钟且为 30 的整数倍", "error"); return; }
  var newStart = startMin;
  var newEnd = newStart + duration;
  if (newStart < DAY_START || newEnd > DAY_END) { toast("超出 08:00–20:00 可排程范围", "error"); return; }
  if (blocksOverlapFixed(dayIndex, newStart, newEnd, null)) { toast("不可覆盖固定事项", "error"); return; }
  state.blocks.push({ id: uid("b"), taskId: taskId || "", title: title, dayIndex: dayIndex, startMin: newStart, endMin: newEnd, fixed: false });
  document.getElementById("block-title").value = "";
  persist(); renderAll(); toast("已添加时间块", "success");
}
function saveReview() {
  state.review.progress = document.getElementById("review-progress").value;
  state.review.deviation = document.getElementById("review-deviation").value;
  state.review.improve = document.getElementById("review-improve").value;
  persist(); toast("周复盘已保存", "success");
}
function resetSample() {
  if (!window.confirm("确定要重置为合成示例吗？所有本地修改将被清除。")) return;
  if (!window.confirm("再次确认：重置将删除当前数据并恢复合成示例，且不可撤销。")) return;
  state = buildSeedState();
  persist(); renderAll(); toast("已重置为合成示例", "info");
}
function openAuthGate() {
  document.getElementById("auth-scope").checked = false;
  document.getElementById("auth-calendar").value = "";
  document.getElementById("auth-message").textContent = "";
  document.getElementById("auth-confirm").disabled = true;
  document.getElementById("auth-dialog").showModal();
}
function updateAuthConfirm() {
  var scope = document.getElementById("auth-scope").checked;
  var cal = document.getElementById("auth-calendar").value;
  document.getElementById("auth-confirm").disabled = !(scope && cal !== "");
}
function confirmAuth() {
  document.getElementById("auth-message").textContent = "模拟授权 / 模拟写入完成，未连接或写入真实日历";
}
function saveBlockEdit() {
  var editTitle = document.getElementById("edit-title");
  var b = editingBlock;
  if (!b) { document.getElementById("block-edit-dialog").close(); return; }
  var title = editTitle.value.trim();
  var dayIndex = Number(document.getElementById("edit-day").value);
  var startMin = parseTime(document.getElementById("edit-start").value);
  var duration = Number(document.getElementById("edit-duration").value);
  if (!title) { toast("标题不能为空", "error"); return; }
  if (b.fixed) {
    b.title = title;
    document.getElementById("block-edit-dialog").close();
    persist(); renderAll(); toast("时间块已更新", "success");
    return;
  }
  if (startMin < 0) { toast("开始时间无效", "error"); return; }
  if (startMin % 30 !== 0) { toast("时间必须按 30 分钟吸附", "error"); return; }
  if (!isFinite(duration) || duration < 30 || duration % 30 !== 0) { toast("时长须为至少 30 分钟且为 30 的整数倍", "error"); return; }
  var newStart = startMin;
  var newEnd = newStart + duration;
  if (newStart < DAY_START || newEnd > DAY_END) { toast("超出 08:00–20:00 可排程范围", "error"); return; }
  var hit = blocksOverlapFixed(dayIndex, newStart, newEnd, b.id);
  if (hit) { toast("不可覆盖固定事项：" + hit.title, "error"); return; }
  b.title = title;
  b.dayIndex = dayIndex;
  b.startMin = newStart;
  b.endMin = newEnd;
  document.getElementById("block-edit-dialog").close();
  persist(); renderAll(); toast("时间块已更新", "success");
}
function onBlockDragStart(e, block) {
  if (block.fixed) { e.preventDefault(); return; }
  dragState = { blockId: block.id, targetDay: block.dayIndex, targetStart: block.startMin };
  e.dataTransfer.effectAllowed = "move";
  try { e.dataTransfer.setData("text/plain", block.id); } catch (err) {}
}
function blockDragEnd() {
  suppressClick = true;
  setTimeout(function () { suppressClick = false; }, 60);
}
function blockClick(b) {
  if (suppressClick) return;
  openBlockEdit(b.id);
}
function onDayDragOver(e, day) {
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  var slots = e.currentTarget.querySelector(".day-slots");
  var rect = slots.getBoundingClientRect();
  var relY = e.clientY - rect.top;
  var raw = DAY_START + (relY / SLOT_H) * SNAP_MIN;
  if (!dragState) return;
  var span = SNAP_MIN;
  var blk = findBlock(dragState.blockId);
  if (blk) span = blk.endMin - blk.startMin;
  var upper = DAY_END - span;
  var snapped = Math.max(DAY_START, Math.min(upper, snap(raw)));
  dragState.targetDay = day;
  dragState.targetStart = snapped;
  showDropIndicator(slots, snapped);
}
function onDayDragLeave(e) {
  clearDropIndicator();
}
function showDropIndicator(slots, snapped) {
  clearDropIndicator();
  var span = SNAP_MIN;
  if (dragState) {
    var b = findBlock(dragState.blockId);
    if (b) span = b.endMin - b.startMin;
  }
  var top = ((snapped - DAY_START) / SNAP_MIN) * SLOT_H;
  var height = (span / SNAP_MIN) * SLOT_H;
  var ind = document.createElement("div");
  ind.className = "drop-indicator";
  ind.style.top = top + "px";
  ind.style.height = height + "px";
  slots.appendChild(ind);
}
function clearDropIndicator() {
  var prev = document.querySelector(".drop-indicator");
  if (prev && prev.parentNode) prev.parentNode.removeChild(prev);
}
function onDayDrop(e, day) {
  e.preventDefault();
  clearDropIndicator();
  if (!dragState) return;
  var start = dragState.targetStart;
  var result = tryMoveBlock(dragState.blockId, day, start);
  dragState = null;
  if (result.ok) {
    persist(); renderAll(); toast("已移动时间块", "success");
  } else {
    toast(result.reason, "error");
  }
}
function bindEvents() {
  document.getElementById("goal-add").addEventListener("click", addGoal);
  document.getElementById("task-add").addEventListener("click", addTask);
  document.getElementById("block-add").addEventListener("click", addBlock);
  document.getElementById("review-save").addEventListener("click", saveReview);
  document.getElementById("export-json").addEventListener("click", downloadJson);
  document.getElementById("export-ics").addEventListener("click", downloadIcs);
  document.getElementById("write-external").addEventListener("click", openAuthGate);
  document.getElementById("reset-sample").addEventListener("click", resetSample);
  document.getElementById("auth-confirm").addEventListener("click", confirmAuth);
  document.getElementById("auth-cancel").addEventListener("click", function () { document.getElementById("auth-dialog").close(); });
  document.getElementById("auth-scope").addEventListener("change", updateAuthConfirm);
  document.getElementById("auth-calendar").addEventListener("change", updateAuthConfirm);
  document.getElementById("edit-save").addEventListener("click", saveBlockEdit);
  document.getElementById("edit-cancel").addEventListener("click", function () { document.getElementById("block-edit-dialog").close(); });
}
var editingBlock = null;
function openBlockEdit(blockId) {
  var b = findBlock(blockId);
  if (!b) return;
  editingBlock = b;
  document.getElementById("edit-title").value = b.title;
  document.getElementById("edit-day").value = String(b.dayIndex);
  document.getElementById("edit-start").value = fmtMin(b.startMin);
  document.getElementById("edit-duration").value = String(b.endMin - b.startMin);
  document.getElementById("edit-day").disabled = b.fixed;
  document.getElementById("edit-start").disabled = b.fixed;
  document.getElementById("edit-duration").disabled = b.fixed;
  document.getElementById("block-edit-dialog").showModal();
}
function init() {
  bindEvents();
  initStorage().then(function () {
    renderAll();
  });
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
