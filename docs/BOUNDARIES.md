# 底座实证接口与覆盖边界

DSH 0.2.2-rc.1

- **DSH `app.asar` 实锤钩子**：注册 `dsh-system-prompt` 上下文提供器（`interpolate: false`），在 `text(context)` 中检查 `const hdr = context?.agent?.session?.header; if (!hdr || hdr.origin === "subagent") return "";`。

- **DSH `app.asar` 实锤管线**：挂接 `dsh-tools` 的 `pre-execute (exec, next)`（拒绝返 `{kind: "deny", reason}`）与 `post-execute (exec, result, next)`（读 `result.isError`），以及 `dsh-llm` 的 `(options, next) => AsyncIterable<StreamChunk>`。

| 执行体 | 当前验证 |
| --- | --- |
| 原生 / 角色子代理 | 身份注入：局部离线验证 |
| schedule / goal | 未测 |
| workflow | 未测 |
| 外部 CLI | 未测 |

Web GUI、Host API、定时任务、record-external-outcome：done 软门禁覆盖未测。

- 边界（P1）：画像与敏感资料仅本地；通知走会话内；目录内可恢复；外部动作逐次授权；
  预算上限由用户设定；不擅装插件、不扩权、不建计划任务；证据四态 = 实测/推断/未测/未验证。
