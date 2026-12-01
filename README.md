# 大统领 · 公开能力发布包（datongling）

> **定位声明**：本仓库是「大统领」体系**公开源码 / 配置 / 规程 / 架构文档**的整理合集，
> **不等于**一个完整自治系统已验收上线。多数组件处于可运行、离线参考、骨架、隔离、
> 实验或文档模板状态；生产放行状态见 [CAPABILITIES.md](CAPABILITIES.md) 与
> [VALIDATION.md](VALIDATION.md)。真实画像、决策、交接、任务进度、会话原文、巡检事件、
> 凭据、日志、数据库与真实影子运行记录**均不在此包内**。

## 这是什么

大统领是一个跨工作区运行的全局层 AI 助手应用，按四层组织：控制面 / 执行面 / 状态面 / 记忆面，
外加接入层与全局层身份串联（后者为 DESIGN_ONLY，见下文）。本包把其中可公开、可离线复核的部分
整理为可上传 GitHub 的发布包。

## 组件导航

| 目录 | 内容 | 状态 |
|---|---|---|
| [components/model-routing](components/model-routing/README.md) | 角色优先三模式模型路由（离线） | 可运行（lib 测试通过） |
| [components/dsh-superagent](components/dsh-superagent/README.md) | 上游 MIT 代码的本地修改/隔离副本 | 隔离 / 未验收 |
| [components/action-control](components/action-control/README.md) | 最小从属动作控制器（离线） | 可运行（离线模块） |
| [components/memory-governance](components/memory-governance/README.md) | 离线资料授权/删除恢复适配器 | 可运行（离线模块） |
| [components/global-watch](components/global-watch/README.md) | 全局事件观察与可选资产写入守卫骨架 | 骨架（未安装；真实 Host 未验收） |
| [components/external-runner](components/external-runner/README.md) | 外部 CLI 执行器精选 | 实验 / Windows-only |
| [components/memory-tombstone](components/memory-tombstone/README.md) | 记忆删除防护流程入口 | 实验（流程约束） |
| [apps/weekly-planner](apps/weekly-planner/原型说明.md) | 周计划低保真原型 | 可运行（本地） |
| [docs/architecture](docs/architecture/00-阅读导航.md) | 架构建设文档 | 文档 |
| [docs/security](docs/security/执行契约与状态映射.md) | 安全/隔离/契约规程 | 文档 |
| [docs/operations](docs/operations/整改闭环-2026-11-13.md) | 运维/整改/试运行 | 文档 |
| [docs/diagrams](docs/diagrams/) | 架构图（HTML） | 文档 |
| [templates](templates/) | 通用模板（AGENTS/提醒/知识库/全局身份） | 模板 |

## 最快安全起步（Quickest safe start，全部离线）

1. 周计划原型（Node，无依赖）：
   ```bash
   node apps/weekly-planner/逻辑验证.cjs
   ```
2. Python 离线模块（标准库，无依赖）：
   ```bash
   python -B -m unittest discover -s components/action-control -p test_control.py -v
   cd components/memory-governance && python -B -m unittest -v test_adapter && cd ../..
   ```
3. 模型路由离线测试（Node 标准库）：
   ```bash
   cd components/model-routing && node test/route-policy.mjs && cd ../..
   ```
4. 完整离线校验（阻断私有串与违禁物）：
   ```bash
   python tools/verify_release.py
   ```

## 安装插件前的审查提示

`components/` 下的 `cordis.patch.yml` 均为**示例配置**；其中 provider/model 只是示例占位，
安装前必须按自己的授权改好，目录可见 ≠ 运行健康。任何插件的安装/启用都需另行授权，
本包不替用户做生产放行。

## 许可证

根目录**不替用户选择开源许可证**（见 [NOTICE.md](NOTICE.md)）。`components/dsh-superagent/`
子组件保留其自身的 MIT LICENSE 与 DeepSeek Harness Team 署名，MIT 仅适用于该子目录。

## 上传

见 [UPLOAD.md](UPLOAD.md)。安全红线见 [SECURITY.md](SECURITY.md)。
