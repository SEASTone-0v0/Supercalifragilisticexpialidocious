/* 周计划低保真原型：无依赖的本地逻辑回归验证。 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const appPath = path.join(__dirname, "app.js");
const htmlPath = path.join(__dirname, "index.html");
const source = fs.readFileSync(appPath, "utf8");
const html = fs.readFileSync(htmlPath, "utf8");
const context = vm.createContext({
  window: { location: { search: "" } },
  document: { readyState: "loading", addEventListener() {} },
  console,
  setTimeout,
  clearTimeout
});
vm.runInContext(source, context, { filename: "app.js" });

const elements = new Map();
function element(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      id,
      value: "",
      textContent: "",
      checked: false,
      disabled: false,
      showModal() { this.open = true; },
      close() { this.open = false; }
    });
  }
  return elements.get(id);
}
context.document.getElementById = id => element(id);
context.toast = () => {};
context.persist = () => {};
context.renderAll = () => {};

let passed = 0;
function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log("PASS " + name);
  } catch (error) {
    console.error("FAIL " + name);
    throw error;
  }
}
function reset() {
  context.state = context.buildSeedState();
}

test("合成数据与固定演示周", () => {
  reset();
  assert.equal(context.state.goals.length, 2);
  assert.equal(context.state.tasks.length, 6);
  assert.equal(context.state.blocks.length, 6);
  assert.equal(context.state.week.start, "2026-11-16");
  assert.equal(context.state.week.end, "2026-11-22");
  assert.equal(context.state.week.tz, "Asia/Shanghai");
});

test("容量按弹性块跨度计算并排除固定事项", () => {
  reset();
  assert.equal(context.flexibleMinutes(0), 420);
  assert.equal(context.computeDayHints(0).over, 60);
  assert.equal(context.flexibleMinutes(1), 90);
  context.findBlock("b3").endMin = 1020;
  assert.equal(context.flexibleMinutes(0), 360);
  assert.equal(context.computeDayHints(0).over, 0);
});

test("初始冲突和缓冲提示可计算", () => {
  reset();
  const monday = context.computeDayHints(0);
  const tuesday = context.computeDayHints(1);
  assert.equal(monday.buffers.length, 1);
  assert.equal(monday.buffers[0].gap, 0);
  assert.equal(tuesday.conflicts.length, 1);
  assert.equal(tuesday.conflicts[0].overlapMin, 30);
});

test("移动时间块后重算容量", () => {
  reset();
  const result = context.tryMoveBlock("b1", 2, 540);
  assert.equal(result.ok, true);
  assert.equal(context.flexibleMinutes(0), 300);
  assert.equal(context.flexibleMinutes(2), 180);
});

test("拖拽跨日并吸附到三十分钟", () => {
  reset();
  const result = context.tryMoveBlock("b1", 2, 556);
  assert.equal(result.ok, true);
  const block = context.findBlock("b1");
  assert.equal(block.dayIndex, 2);
  assert.equal(block.startMin, 570);
  assert.equal(block.endMin, 690);
});

test("固定事项不可拖动", () => {
  reset();
  const result = context.tryMoveBlock("b5", 0, 540);
  assert.equal(result.ok, false);
  assert.match(result.reason, /固定事项不可拖动/);
  assert.equal(context.findBlock("b5").dayIndex, 1);
  assert.equal(context.findBlock("b5").startMin, 600);
});

test("弹性块不可覆盖固定事项", () => {
  reset();
  const result = context.tryMoveBlock("b4", 1, 600);
  assert.equal(result.ok, false);
  assert.match(result.reason, /不可覆盖固定事项/);
  assert.equal(context.findBlock("b4").startMin, 540);
});

test("缓冲在间隔达到十五分钟后消失", () => {
  reset();
  const block = context.findBlock("b3");
  block.startMin = 975;
  block.endMin = 1095;
  assert.equal(context.computeDayHints(0).buffers.length, 0);
  reset();
  const result = context.tryMoveBlock("b3", 0, 990);
  assert.equal(result.ok, true);
  assert.equal(context.computeDayHints(0).buffers.length, 0);
});

test("超出排程窗口的移动被拒绝", () => {
  reset();
  const result = context.tryMoveBlock("b1", 0, 1140);
  assert.equal(result.ok, false);
  assert.match(result.reason, /超出 08:00–20:00/);
});

test("ICS 导出结构、稳定 UID 与文本转义", () => {
  reset();
  const first = context.buildIcs();
  assert.equal((first.match(/BEGIN:VEVENT/g) || []).length, 6);
  assert.match(first, /BEGIN:VCALENDAR/);
  assert.match(first, /VERSION:2.0/);
  assert.match(first, /TZID:Asia\/Shanghai/);
  assert.match(first, /UID:b1@weekly-planner.local/);
  assert.doesNotMatch(first, /VALARM|ATTENDEE|ORGANIZER|https?:\/\//);
  assert.equal(context.buildIcs(), first);
  context.findBlock("b1").title = "A\\B,C;D\nE";
  const escaped = context.buildIcs();
  assert.match(escaped, /SUMMARY:A\\\\B\\,C\\;D\\nE/);
});

test("JSON 状态可以标准解析并恢复", () => {
  reset();
  const roundTrip = JSON.parse(JSON.stringify(context.state));
  assert.equal(roundTrip.blocks.length, 6);
  assert.equal(roundTrip.review.progress, "");
  assert.equal(roundTrip.dailyStatus["0"], "进行中");
});

test("页面 CSP 与代码保持网络隔离", () => {
  assert.match(html, /connect-src 'none'/);
  assert.doesNotMatch(html, /https?:\/\//i);
  assert.doesNotMatch(source, /\bfetch\s*\(|XMLHttpRequest|WebSocket|sendBeacon/);
});

test("周目标与任务录入、裁剪和边界校验", () => {
  reset();
  element("goal-title").value = "  新目标  ";
  context.addGoal();
  assert.equal(context.state.goals.length, 3);
  assert.equal(context.state.goals[2].title, "新目标");
  element("goal-title").value = "x".repeat(121);
  context.addGoal();
  assert.equal(context.state.goals.length, 3);

  element("task-title").value = "  新任务  ";
  element("task-hours").value = "1.5";
  element("task-goal").value = "g1";
  context.addTask();
  assert.equal(context.state.tasks.length, 7);
  assert.equal(context.state.tasks[6].title, "新任务");
  assert.equal(context.state.tasks[6].hours, 1.5);
  element("task-hours").value = "1.25";
  context.addTask();
  assert.equal(context.state.tasks.length, 7);
});

test("时间块表单拒绝非网格时间和非法时长", () => {
  reset();
  element("block-title").value = "新时间块";
  element("block-day").value = "3";
  element("block-task").value = "";
  element("block-start").value = "09:15";
  element("block-duration").value = "60";
  context.addBlock();
  assert.equal(context.state.blocks.length, 6);
  element("block-start").value = "09:00";
  element("block-duration").value = "45";
  context.addBlock();
  assert.equal(context.state.blocks.length, 6);
  element("block-duration").value = "30";
  context.addBlock();
  assert.equal(context.state.blocks.length, 7);
  assert.equal(context.flexibleMinutes(3), 30);
});

test("周复盘三个字段可保存到本地状态", () => {
  reset();
  element("review-progress").value = "完成原型";
  element("review-deviation").value = "容量超估";
  element("review-improve").value = "保留缓冲";
  context.saveReview();
  assert.equal(context.state.review.progress, "完成原型");
  assert.equal(context.state.review.deviation, "容量超估");
  assert.equal(context.state.review.improve, "保留缓冲");
});

test("JSON 与 ICS 使用本地约定文件名和内容", () => {
  reset();
  const downloads = [];
  context.download = (filename, text, mime) => downloads.push({ filename, text, mime });
  context.downloadJson();
  context.downloadIcs();
  assert.equal(downloads[0].filename, "weekly-plan.json");
  assert.equal(JSON.parse(downloads[0].text).week.start, "2026-11-16");
  assert.equal(downloads[1].filename, "weekly-plan.ics");
  assert.equal(downloads[1].text, context.buildIcs());
});

test("外部写入授权门缺任一条件均不可确认", () => {
  const scope = element("auth-scope");
  const calendar = element("auth-calendar");
  const confirm = element("auth-confirm");
  scope.checked = false;
  calendar.value = "";
  context.updateAuthConfirm();
  assert.equal(confirm.disabled, true);
  scope.checked = true;
  context.updateAuthConfirm();
  assert.equal(confirm.disabled, true);
  calendar.value = "mock-a";
  scope.checked = false;
  context.updateAuthConfirm();
  assert.equal(confirm.disabled, true);
  scope.checked = true;
  context.updateAuthConfirm();
  assert.equal(confirm.disabled, false);
  context.confirmAuth();
  assert.match(element("auth-message").textContent, /未连接或写入真实日历/);
});

test("重置示例必须通过两次确认", () => {
  reset();
  context.state.goals.push({ id: "custom", title: "自定义" });
  let answers = [false];
  context.window.confirm = () => answers.shift();
  context.resetSample();
  assert.equal(context.state.goals.length, 3);
  answers = [true, false];
  context.resetSample();
  assert.equal(context.state.goals.length, 3);
  answers = [true, true];
  context.resetSample();
  assert.equal(context.state.goals.length, 2);
  assert.equal(context.findGoal("custom"), null);
});

console.log("SUMMARY " + passed + " passed, 0 failed");
