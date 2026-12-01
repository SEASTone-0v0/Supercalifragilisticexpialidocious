// dsh-global-watch 事件观察与可选资产写入守卫骨架（安装启用需另行授权）
// 模板来源：components/model-routing/lib/index.js attachRuntimeHooks（仅有离线测试，真实 Host 未验收）。
// 普通事件处理器只观察记录；资产守卫须显式配置 DSH_GLOBAL_ASSET_MARK，未配置时停用。
import { appendFile, mkdir } from "node:fs/promises";
import path from "node:path";

const OUT_DIR = process.env.DSH_GLOBAL_WATCH_OUT_DIR ?? path.join(process.env.DSH_PROFILE_DIR ?? process.cwd(), "global-watch");
const outFile = () => path.join(OUT_DIR, `events-${new Date().toISOString().slice(0, 10)}.jsonl`);

async function record(kind, payload) {
  try {
    await mkdir(OUT_DIR, { recursive: true });
    await appendFile(outFile(), JSON.stringify({ at: new Date().toISOString(), kind, ...payload }) + "\n", "utf8");
  } catch {
    /* 观察失败不影响 Host */
  }
}

export function apply(ctx) {
  // 新代理/会话创建：全局感知的入口事件
  ctx.on("agent/created", (info) => {
    const agent = info?.agent ?? info ?? {};
    void record("agent/created", {
      agentId: agent.id ?? "",
      origin: agent.session?.header?.origin ?? "",
      sessionId: agent.session?.header?.sessionId ?? agent.sessionId ?? "",
      cwd: agent.session?.header?.cwd ?? "",
      model: agent.model ?? "",
    });
    return undefined; // 纯观察事件，无 next 链
  });

  // 子代理结束：执行动态（2026-11-23 二次修：实测 payload={runId,provider,parentSessionId,id,local,stopReason,lastAssistantMessage}，成功标志=stopReason:"completed"）
  ctx.on("subagent/end", (info) => {
    const texts = Array.isArray(info?.lastAssistantMessage)
      ? info.lastAssistantMessage.filter((p) => p?.type === "text").map((p) => p.text ?? "").join(" ")
      : "";
    void record("subagent/end", {
      childId: info?.subagentId ?? info?.childId ?? info?.id ?? "",
      status: info?.stopReason ?? info?.status ?? "",
      result: texts.slice(0, 200),
      runId: info?.runId ?? "",
      parentSessionId: info?.parentSessionId ?? "",
    });
    return undefined;
  });

  // LLM 流（仅记元数据，不记内容）：模型/会话活跃信号
  ctx.on("llm/stream", (options, next) => {
    void record("llm/stream", { sessionId: options?.sessionId ?? "", provider: options?.provider ?? "", model: options?.model ?? "" });
    return typeof next === "function" ? next() : undefined;
  });

  // 可选的全局资产写入守卫与审计；空标识必须显式停用，避免 includes("") 恒真。
  // exec 结构参考历史路由插件试验：{name, arguments, agent:{id, session.header.cwd}}。
  const ASSET_MARK = process.env.DSH_GLOBAL_ASSET_MARK ?? "";
  const ASSET_KEYS = ["画像", "知识库", "决策记录", "AGENTS.md", "提醒策略", "identity"];
  const WRITE_TOOLS = new Set(["write", "edit", "ops_bash", "pwsh", "run_code", "ops_edit_file", "ops_write_file"]);

  // 已配置时，非建设专区会话写命中资产 → pre-execute 返回 deny；未配置/不命中走 next()。
  // 决策结构参考官方 extension-cookbook 与历史本机试验；当前真实 Host 拒绝语义和旁路未验收。
  function guardTarget(exec) {
    if (!ASSET_MARK) return "";
    const name = String(exec?.name ?? "");
    if (!WRITE_TOOLS.has(name)) return "";
    const args = exec?.arguments ?? {};
    const target = String(args.file_path ?? args.path ?? args.command ?? args.code ?? "");
    return target.includes(ASSET_MARK) && ASSET_KEYS.some((k) => target.includes(k)) ? target.slice(0, 300) : "";
  }
  ctx.on("tools/pre-execute", (exec, next) => {
    const target = guardTarget(exec);
    const cwd = String(exec?.agent?.session?.header?.cwd ?? "");
    if (!target || cwd.includes(ASSET_MARK)) return typeof next === "function" ? next() : { kind: "allow" };
    void record("global-asset-deny", {
      tool: String(exec?.name ?? ""), target,
      agentId: String(exec?.agent?.id ?? ""), sessionCwd: cwd,
    });
    return { kind: "deny", reason: "建设专区：全局资产（画像/知识库/决策记录等）仅允许主工作区会话写入；当前会话在其他工作区，写入已被软件层拒绝。请转建设专区会话执行。" };
  });
  ctx.on("tools/post-execute", (exec, result, next) => {
    try {
      if (!result?.isError) {
        const name = String(exec?.name ?? "");
        if (ASSET_MARK && WRITE_TOOLS.has(name)) {
          const args = exec?.arguments ?? {};
          const target = String(args.file_path ?? args.path ?? args.command ?? args.code ?? "");
          if (target.includes(ASSET_MARK) && ASSET_KEYS.some((k) => target.includes(k))) {
            const cwd = String(exec?.agent?.session?.header?.cwd ?? "");
            void record("global-asset-write", {
              tool: name,
              target: target.slice(0, 300),
              agentId: String(exec?.agent?.id ?? ""),
              sessionCwd: cwd,
              inChiefZone: cwd.includes(ASSET_MARK),
            });
          }
        }
      }
    } catch { /* 观察失败不影响 Host */ }
    return typeof next === "function" ? next() : undefined;
  });

  ctx.logger?.info?.("[dsh-global-watch] 事件层骨架已挂载（落盘 " + OUT_DIR + "/events-*.jsonl）");
}

export default { apply };
