# 底座接口与覆盖边界

目标底座：**DSH 0.2.2-rc.1**

## 实证挂接接口

- **根会话系统提示词**：向 `systemPrompt` 注册 `dsh-chief-identity.card`（`order: 880`，`interpolate: false`），并在 `text(context)` 内校验 `const hdr = context?.agent?.session?.header; if (!hdr || hdr.origin === "subagent") return "";`，确保子代理零注入。
- **工具与模型管线**：监听 `session/event`、`session/disposed`、`fs/*-intent`、`tools/pre-execute`（拦截返回 `{kind: "deny", reason}`）、`tools/post-execute`（读取 `result.isError`）与 `llm/stream`（透传 `AsyncIterable<StreamChunk>` 并计费）。

## 当前验证覆盖

| 执行体 | 当前验证状态 |
| --- | --- |
| 原生 / 角色子代理 | 身份注入与工具守卫：局部离线实测 |
| schedule / goal | 未测 |
| workflow | 未测 |
| 外部 CLI | 未测（独立进程内部文件操作绕过 Host 工具层） |

> Web GUI、Host API、定时任务及 `record-external-outcome` 路径下的 `done` 软门禁覆盖均为**未测**，由晨检只读对账兜底。

## P1 协作红线

- 画像与敏感资料仅留本地，绝不入云；通知仅限当前会话；目录内修改须可恢复。
- 外部动作逐次授权；预算上限由用户设定；不擅自装插件、不扩权、不私建计划任务。
- 所有验证结论严格区分证据四态：**实测 / 推断 / 未测 / 未验证**。
