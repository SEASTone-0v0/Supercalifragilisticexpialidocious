import { join } from "node:path";
import { cachedReader, chiefHome, loadConfig } from "./config.js";

const SAFE = "画像与敏感资料仅本地；外部动作逐次授权。";
const LIMITS = { identityBytes: 768, handoffBytes: 2304, habitsBytes: 2304, indexBytes: 768 };

function block(text, limit) {
  let remaining = limit;
  const lines = [];
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) continue;
    const size = Buffer.byteLength(line) + 1;
    if (size <= remaining) {
      lines.push(line);
      remaining -= size;
    }
  }
  return lines.join("\n");
}

export function apply(ctx, config) {
  const home = chiefHome(config);
  const read = cachedReader();
  ctx.inject(["systemPrompt"], scoped => {
    const prompt = scoped.get?.("systemPrompt") ?? scoped.systemPrompt ?? ctx.systemPrompt;
    prompt?.context({
      name: "dsh-chief-identity.card",
      order: 880,
      required: false,
      interpolate: false,
      text(context) {
        const hdr = context?.agent?.session?.header;
        if (!hdr || hdr.origin === "subagent") return "";
        const cfg = loadConfig(home, read);
        if (!cfg) return SAFE;
        const limit = key => {
          const value = cfg.injection?.[key];
          return Number.isInteger(value) ? Math.max(0, Math.min(value, LIMITS[key])) : LIMITS[key];
        };
        const names = key => cfg.identity[key].replace(/[\r\n]/g, " ");
        const identity = read(join(home, "identity-card.md")) || "{{assistantName}} {{callUser}}";
        const card = identity.replace(/\{\{(assistantName|callUser)\}\}/g, (_, key) => names(key));
        return [
          block(SAFE + "\n" + card, limit("identityBytes")),
          block(read(join(home, "handoff.md")), limit("handoffBytes")),
          block(read(join(home, "habits.md")), limit("habitsBytes")),
          block(read(join(home, "playbooks", "INDEX.md")), limit("indexBytes")),
        ].filter(Boolean).join("\n");
      },
    });
  });
}
