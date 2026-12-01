# 任务结束 → 通知发起会话一次：契约审查与缺口

目标（economy-phase3 任务2）：在 Host 代码层监听「任务结束」，向指定发起会话投递一次通知，满足：持久去重、防重启重复、只终态触发、不跨权限、优先原生契约、不猜接口、不用 LLM 轮询 / 定时任务 / 截图。

## 已核实的原生契约（asar：dsh-subagent / dsh-agent-team / dsh-agent-preset）

### 事件机制
- `ctx.on(event, handler)` 订阅 cordis 事件；`ctx.emit(event, payload)` 发布。
- `session.append(type, data)` 把事件写入会话日志；`ctx.on('session/event', (session, event) => ...)` 观察；`session.snapshotEvents()` 回放。
- 已知会话事件类型（dsh-agent-team）：`team/mode`、`team/member`、`team/task`、`team/message/delivered`。没有 `task/end`。

### 真实存在的终态事件
- `ctx.on('subagent/end', info)`，info: SubagentRunEndInfo = { runId, provider, parentSessionId, id, local, stopReason, lastAssistantMessage? }。这是**子代理运行**的终态事件（本插件已在 attachRuntimeHooks 用它更新账本），对应子代理激活结束，**不是** Host task-board 卡片结束。

### 投递契约
- `Agent.send(message, target, wakeup)`、`Agent.followup/steer/inject`。
- `Agent.inbox`：nextTurn / nextStep / append / prepend / clear / replace / remove / splice。
- `subagents.sendMessage(sender, targetId, content, options)` → MessageId。
- 子代理事件：`agent/inbox/inserted | claimed | discarded`、`agent/created`、`agent/error`。

### 插件 Service 契约
- `serviceOf([ctx], name)`；`ctx.inject([...], cb)`；`webServer.register({ kind: 'exact', path, handler })`。
- `ctx.subagents`：getProvider(name) / startActivation(spec) / registerProvider / rootOf / namesOf / listDescendants / sendMessage。
- 资源用 `ctx.effect` / `ctx.on` 注册并返回清理函数。

## 明确缺口（阻塞实现，按任务书不猜接口）

Host task board（`task_board_create/list/get/run/manage/schedule/set_parent/update`）是 **Host 权威账本**，不是 cordis 事件。asar 内不存在 dsh-task-board 包，也没有 `task-board/*`、`task/end` 事件；唯一命中的 `task-board.ts` 来自已废弃的 dsh-agent-team「Team」特性，与 Host task_board_* 工具无关。

因此：
- 不存在可 `ctx.on()` 的「Host task board 卡片进入终态」原生事件。
- 无法在不猜接口的前提下实现「任务结束 → 通知发起会话一次」。

## 若未来 Host 暴露终态事件的实现草图（当前不实现）

假设出现 `ctx.on('task-board/end', info)`（info 含 taskId + originSessionId + 终态 status）：

1. 去重 / 防重启：在发起会话上 `session.append('economy/task-notified', { taskId, terminalStatus, notifiedAt })` 持久化「已通知」标记；投递前用 `snapshotEvents()` 检查 `economy/task-notified` 是否已含该 taskId，已含则跳过（幂等、防重启重复）。
2. 只终态触发：仅当 `status ∈ { done, failed }` 才投递；running / backlog / todo 不触发。
3. 投递一次：`originAgent.send(通知消息, inboxTarget, wakeup = true)`（或 `subagents.sendMessage`），投递成功后写入 `economy/task-notified` 标记。
4. 不跨权限：仅当 `originSessionId` 是当前插件能合法寻址的会话（同树 / 已授权）才投递；否则跳过。

这是「若事件存在」的草图，当前因缺事件而不落地。

## 人工验收替代

1. 发起方在任务完成后用 `task_board_get(taskId)` 读取 done / failed 列与最后一次执行结果，人工确认并向发起会话发一条消息。
2. 或由执行该卡片的 runner 会话在结束回合内，用现有 `agent.send` / `send_message` 主动通知发起方（运行时会话内动作，不依赖新插件）。

## 结论

任务2 按任务书「无合法准确事件或投递契约则不猜接口」处理：**不实现**猜测性插件，交付上述缺口与人工验收替代。投递契约本身真实可用（agent.send / session.append 持久去重），唯一缺失是 Host task-board 的终态事件。
