// components/global-watch/test.mjs — 离线单测：fake ctx 捕获事件，验证 JSONL 落盘与 next 调用。
// 不把真实工作区路径写进代码；测试后清理临时目录。
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const tmp = await mkdtemp(path.join(os.tmpdir(), "gw-test-"));
process.env.DSH_GLOBAL_WATCH_OUT_DIR = tmp;
process.env.DSH_GLOBAL_ASSET_MARK = "CHIEF"; // 占位标记，非真实工作区名

const events = [];
let llmNextCalled = false;
let postExecNextCalled = false;
let preExecAllowNextCalled = false;
let preExecDenyNextCalled = false;
const ctx = {
  logger: { info() {} },
  on(kind, handler) {
    events.push([kind, handler]);
  },
};

const { apply } = await import(pathToFileURL(path.join(process.cwd(), "index.js")).href);
apply(ctx);

assert.deepEqual(
  events.map(([k]) => k),
  ["agent/created", "subagent/end", "llm/stream", "tools/pre-execute", "tools/post-execute"],
);

events[0][1]({ agent: { id: "a1", session: { header: { origin: "o", sessionId: "s1", cwd: "/tmp/x" } }, model: "m" } });
events[1][1]({ subagentId: "c1", stopReason: "completed", lastAssistantMessage: [{ type: "text", text: "hello" }] });
events[2][1]({ sessionId: "s2", provider: "p", model: "m" }, () => { llmNextCalled = true; });
const deny = events[3][1](
  { name: "write", arguments: { file_path: "CHIEF/画像/x.md" }, agent: { id: "a1", session: { header: { cwd: "/tmp/other" } } } },
  () => { preExecDenyNextCalled = true; },
);
assert.equal(deny.kind, "deny");
assert.equal(preExecDenyNextCalled, false, "deny must not call next");
events[3][1](
  { name: "write", arguments: { file_path: "CHIEF/画像/x.md" }, agent: { id: "a1", session: { header: { cwd: "/tmp/CHIEF/session" } } } },
  () => { preExecAllowNextCalled = true; },
);
events[4][1](
  { name: "write", arguments: { file_path: "CHIEF/决策记录/x.md" }, agent: { id: "a1", session: { header: { cwd: "/tmp/x" } } } },
  { isError: false },
  () => { postExecNextCalled = true; },
);

// 等异步落盘
await new Promise((r) => setTimeout(r, 50));

const files = await import("node:fs/promises").then((f) => f.readdir(tmp));
assert.equal(files.length, 1, "expected one JSONL file");
const content = await readFile(path.join(tmp, files[0]), "utf8");
const lines = content.trim().split("\n");
assert.equal(lines.length, 5, "expected 5 events written");
assert.ok(lines.every((l) => { try { return typeof JSON.parse(l) === "object"; } catch { return false; } }), "all lines valid JSONL");
assert.equal(llmNextCalled, true, "llm/stream next must be called");
assert.equal(preExecAllowNextCalled, true, "pre-execute allow next must be called");
assert.equal(postExecNextCalled, true, "tools/post-execute next must be called");

// 未配置 ASSET_MARK：资产守卫与资产写日志均停用，普通事件观察不受影响。
process.env.DSH_GLOBAL_ASSET_MARK = "";
const disabledEvents = [];
const disabledModule = await import(pathToFileURL(path.join(process.cwd(), "index.js")).href + "?disabled");
disabledModule.apply({
  logger: { info() {} },
  on(kind, handler) { disabledEvents.push([kind, handler]); },
});
let disabledPreNextCalled = false;
let disabledPostNextCalled = false;
const disabledPre = disabledEvents.find(([kind]) => kind === "tools/pre-execute")[1];
disabledPre(
  { name: "write", arguments: { file_path: "CHIEF/画像/x.md" }, agent: { id: "a2", session: { header: { cwd: "/tmp/other" } } } },
  () => { disabledPreNextCalled = true; },
);
assert.equal(disabledPreNextCalled, true, "unconfigured asset guard must call next");
const disabledPost = disabledEvents.find(([kind]) => kind === "tools/post-execute")[1];
disabledPost(
  { name: "write", arguments: { file_path: "CHIEF/画像/x.md" }, agent: { id: "a2", session: { header: { cwd: "/tmp/other" } } } },
  { isError: false },
  () => { disabledPostNextCalled = true; },
);
assert.equal(disabledPostNextCalled, true, "unconfigured post-execute must call next");
await new Promise((r) => setTimeout(r, 50));
assert.deepEqual(await import("node:fs/promises").then((f) => f.readdir(tmp)), files, "unconfigured guard must not create files");
assert.equal(await readFile(path.join(tmp, files[0]), "utf8"), content, "unconfigured guard must not append asset logs");

await rm(tmp, { recursive: true, force: true });
console.log("ok - global-watch offline test");
