# dsh-global-watch（事件观察与可选写入守卫骨架·未安装）

未安装启用。**安装启用需另行授权**（P1：不擅装插件）。

## 事件观察

- 订阅 `agent/created`、`subagent/end`、`llm/stream`，把事件元数据落盘为 `<OUT_DIR>/events-YYYYMMDD.jsonl`；这些观察处理器不修改事件负载。
- 输出目录优先读取 `DSH_GLOBAL_WATCH_OUT_DIR`；否则使用 `DSH_PROFILE_DIR/global-watch`，再退化为当前工作目录下的 `global-watch`。日志可能包含会话、路径与结果摘要，禁止提交公开仓库。
- 用法参考：`components/model-routing/lib/index.js` 的 `attachRuntimeHooks`（`ctx.on` 签名有离线测试，真实 Host 兼容性未验收）。

## 可选的建设专区写入守卫

- 另订阅 `tools/pre-execute` 与 `tools/post-execute`。只有显式设置 `DSH_GLOBAL_ASSET_MARK` 后，才启用主工作区资产写入守卫和对应审计日志；**未设置或设置为空字符串时，这两项资产处理均停用**，普通事件观察不受影响。
- `DSH_GLOBAL_ASSET_MARK` 应设置为主工作区路径中稳定且唯一的标识片段。命中该标识且目标含 `画像`、`知识库`、`决策记录`、`AGENTS.md`、`提醒策略` 或 `identity` 时，非主工作区会话的写工具调用会返回 deny；主工作区会话调用进入 `next()`。
- 这是路径字符串级软件骨架，不是 OS 权限边界；`ops_bash` 等命令只检查命令文本，不能证明所有间接写入都被覆盖。真实 Host 的拒绝语义、旁路与故障场景均 **NOT_TESTED**，不得据此宣称建设专区已在生产强制隔离。
- 离线测试覆盖：5 个 handler、JSONL 落盘、已配置时跨工作区 deny/同工作区 allow，以及未配置时放行且不新增资产日志。

## 安装与后续

- `cordis.patch.yml` 是示例；安装需通过 `plugin_manager install_bundle` 指向本目录，并另行获得授权。
- 后续可让晨间巡检消费事件流；实时通知需另接 notification/会话消息服务，接口待定。
- 历史 `subagent/end` 字段校正：payload 含 `runId/provider/parentSessionId/id/local/stopReason/lastAssistantMessage`；成功标志为 `stopReason:"completed"`，落盘时正文摘要最多保留 200 字符。
