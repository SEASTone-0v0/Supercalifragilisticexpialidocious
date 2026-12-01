# 能力矩阵（CAPABILITIES）

> 状态四态约定：**可运行**（有离线测试并已通过）/ **离线参考**（离线逻辑，未接真实环境）/
> **隔离**（刻意隔离或拒绝，未验收）/ **骨架**（仅结构）/ **实验**（未验收）/ **文档模板**。
> 历史失败与未验收边界**保留**，不为了显得完整而删除。

| 能力 | 位置 | 状态 | 说明 |
|---|---|---|---|
| 角色优先三模式模型路由 | components/model-routing | 可运行 | lib 离线单测通过；smoke 实测 FAILED（历史隔离不兼容）；modes-client 依赖未装 NOT_TESTED |
| 模型分层分类（四档） | components/model-routing/lib/tiers.js | 离线参考 | 源方案未配置时安全返回 not configured |
| 最小从属动作控制器 | components/action-control | 可运行 | 离线、合成 sink；不接 Host/真实账户 |
| 离线资料授权/删除恢复适配器 | components/memory-governance | 可运行 | 离线、合成 key；不接 Hindsight |
| 全局事件观察与可选资产写入守卫 | components/global-watch | 骨架 | 未安装；未配置资产标识时守卫停用；真实 Host 拒绝语义未验收；日志可能敏感 |
| 外部 CLI 执行器（Kimi/CodeBuddy） | components/external-runner | 实验 | Windows-only；外部 CLI 与 zstandard 自备；cwd+diff 非 OS 沙箱 |
| 记忆删除防护（tombstone） | components/memory-tombstone | 实验 | 仅流程入口约束；直接 API 可绕过；衍生删除未测 |
| 周计划低保真原型 | apps/weekly-planner | 可运行 | 本地逻辑验证通过；浏览器验收未跑 |
| 架构建设文档 | docs/architecture | 文档模板 | 保留日期与历史状态 |
| 安全/隔离/契约规程 | docs/security | 文档 | — |
| 运维/整改/试运行 | docs/operations | 文档 | 影子运行指标为通用模板 |
| 架构图 | docs/diagrams | 文档 | 主 HTML 已核对无私有串 |
| 全局层身份与跨工作区串联 | docs/architecture/global-layer.md | **未实现** | DESIGN_ONLY / NOT_IMPLEMENTED；见 templates/global-identity/ |

## 明确 NOT_APPROVED / NOT_TESTED（如实保留）

- `components/dsh-superagent` 全测试：当前无依赖 → **NOT_TESTED**；`apply()` 隔离拒绝与
  legacy tests 可能失败为**刻意保留的 guard**，不为通过测试而解除。
- 真实 Host Task Board CAS/调度/goal 激活、真实账户 fencing、OS 沙箱/进程强杀、
  真实影子运行：均 **NOT_TESTED**，不放行。
- 全局层身份：仅范围与设计已定，**NOT_IMPLEMENTED**，无实际 AGENTS 指针/索引/计划任务。
