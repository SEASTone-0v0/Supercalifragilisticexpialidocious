import fs from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";
import { randomUUID } from "node:crypto";
import { dispatch } from "./execution.js";

export function apply(ctx, config) {
  const home = resolve(process.env.DSH_CHIEF_HOME || config?.chiefHome || join(homedir(), ".dsh-chief"));
  ctx.inject(["tools"], scoped => {
    for (const [name, key] of [["dispatch_tier", "tier"], ["role_subagent", "roleId"]]) {
      scoped.tools.register({
        name, description: "Delegate one task using a configured fast, code or deep tier.",
        parameters: {type:"object", required:[key, "prompt"], additionalProperties:false,
          properties:Object.fromEntries([key, "prompt", "description", "cwd"].map(k => [k,{type:"string"}]))},
        output: {schema:{type:"string"}, render: (_, text) => [{type:"text",text}]},
        async execute(args, exec) {
          const cfg = JSON.parse(fs.readFileSync(join(home,"config.json"),"utf8").replace(/^\uFEFF/, ""));
          const policy = scoped.get("subagentModelSelection")?.current();
          const invoke = async (parameters, signal) => {
            const batch = await scoped.tools.execute({
              calls:[{type:"tool-call",id:randomUUID(),name:"subagent",arguments:JSON.stringify(parameters)}],
              agent:exec.agent, toolSet:exec.toolSet, signal
            });
            const result = batch.results[0].result;
            if (result.isError) {
              const info = result.error?.info;
              const message = result.error?.message ?? result.content?.find(c=>c.type==="text")?.text;
              const error = Object.assign(new Error(message ?? "Subagent dispatch failed"), info);
              if (info?.code === "ABORTED_BEFORE_DISPATCH" && signal.reason?.name === "TimeoutError") {
                error.code = "timeout";
              }
              error.subagentId ??= result.value?.subagentId ?? result.meta?.subagentId;
              error.activationId ??= result.value?.activationId ?? result.meta?.activationId;
              throw error;
            }
            return result.content.map(block => block.text ?? "").join("\n");
          };
          return dispatch(cfg.routing, policy, args[key], args, exec.signal, invoke, event => {
            fs.mkdirSync(join(home,"logs"),{recursive:true});
            fs.appendFileSync(join(home,"logs","routing.jsonl"),JSON.stringify({at:new Date(), ...event})+"\n");
          });
        }
      });
    }
  });
}
