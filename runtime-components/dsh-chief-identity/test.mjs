import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync, utimesSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { apply } from "./index.js";

const root = { agent: { session: { header: {} } } };
function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), "chief-"));
  const old = process.env.DSH_CHIEF_HOME;
  process.env.DSH_CHIEF_HOME = dir;
  t.after(() => {
    if (old === undefined) delete process.env.DSH_CHIEF_HOME;
    else process.env.DSH_CHIEF_HOME = old;
    rmSync(dir, { recursive: true, force: true });
  });
  let provider;
  apply({ inject(names, cb) {
    assert.deepEqual(names, ["systemPrompt"]);
    cb({ get: () => ({ context(p) { provider = p; } }) });
  } });
  assert.equal(provider.interpolate, false);
  mkdirSync(join(dir, "playbooks"));
  return { dir, text: provider.text, put: (path, value) => writeFileSync(join(dir, path), value) };
}

test("missing header and subagents receive nothing; malformed config degrades locally", t => {
  const { text, put } = fixture(t);
  for (const ctx of [null, {}, { agent: { session: { header: { origin: "subagent" } } } }]) {
    assert.equal(text(ctx), "");
  }
  put("handoff.md", "private-handoff");
  const safe = text(root);
  assert.ok(safe && !safe.includes("private-handoff"));
  for (const config of ["null", "{", "{}", '{"identity":null}']) {
    put("config.json", config);
    assert.equal(text(root), safe);
  }
});

test("independent UTF-8 bounds, whole lines, identity rendering and cache refresh", t => {
  const { dir, text, put } = fixture(t);
  put("config.json", "\uFEFF" + JSON.stringify({ identity: { assistantName: "助手", callUser: "用户" } }));
  put("identity-card.md", "{{assistantName}}/{{callUser}}");
  for (const [path, mark] of [["handoff.md","甲"], ["habits.md","乙"], ["playbooks/INDEX.md","丙"]]) {
    put(path, "超".repeat(3000) + "\n" + (mark.repeat(30) + "\n").repeat(90));
  }
  const result = text(root);
  assert.ok(result.includes("助手/用户"));
  assert.ok(Buffer.byteLength(result) <= 6144);
  assert.ok(!/[超�]/u.test(result));
  for (const [mark, limit] of [["甲",2304], ["乙",2304], ["丙",768]]) {
    const rows = result.split("\n").filter(s => s.startsWith(mark));
    assert.ok(rows.length && rows.every(s => s === mark.repeat(30)));
    assert.ok(Buffer.byteLength(rows.join("\n")) <= limit);
  }
  put("handoff.md", "one");
  assert.ok(text(root).includes("one"));
  put("handoff.md", "two");
  utimesSync(join(dir, "handoff.md"), new Date(0), new Date(0));
  assert.ok(text(root).includes("two"));
});
