# Host 接入与 worker 隔离：第二轮整改

> **本轮已交付：工作区原型三入口防误启、负例测试、真实构建及回归证据。全量回归未通过；系统放行仍为 NOT_APPROVED，不进入 P5。**
> 未安装/启用此原型，未修改/重启运行中的 DSH，未恢复 Hindsight，未创建账户或修改 ACL/防火墙，未接入真实敏感资料。独立 worker 与真实 Host 集成仍未实施。

## 1. 已核实的接入缺口

- [主插件入口](<../../components/dsh-superagent/src/index.ts>)原实现直接构造 Runtime；[Runtime](<../../components/dsh-superagent/src/app/runtime.ts#L87-L138>)创建本地 SQLite、Engine、Ticket、effects 和 worker，不能充当 Host 权威 Task/Run。本轮仅封正常激活入口，没有把这套运行链改造成 Host adapter。
- [GitHub 入口](<../../components/dsh-superagent/src/sources/github.ts>)、[飞书入口](<../../components/dsh-superagent/src/sources/feishu.ts>)原实现分别注册来源和后台轮询；[构建配置](<../../components/dsh-superagent/tsdown.config.ts>)将三者输出为独立服务端入口，不能只封主入口。
- [环境实现](<../../components/dsh-superagent/src/infra/environment.ts#L1-L4>)明确 worker 使用 operator OS user。[runAsWorker](<../../components/dsh-superagent/src/infra/environment.ts#L127-L129>)仅调用 subprocess.spawn；路径分区、环境变量、CLI shim 不是 SID、ACL 或网络隔离。
- [Sessions](<../../components/dsh-superagent/src/app/sessions.ts>)会为 worker 设置 danger-full-access；只给 shell 换用户，不能隔离同一 Host 中其余读文件/网络/会话工具。
- [后台清理](<../../components/dsh-superagent/src/executor/background.ts>)的限时等待/吞掉等待错误不等于进程树终止 ACK；[执行器](<../../components/dsh-superagent/src/executor/dsh.ts>)仍有会话前 prepare、handoff 等未受真实 Host Grant/fence 约束的执行路径。
- [本地 effects](<../../components/dsh-superagent/src/app/effects.ts>)在远端处理成功后、本地删除前存在崩溃窗口。现有 GitHub marker、飞书幂等键和交付去重是局部保护，不能泛化为所有效应 exactly-once，也不应称作完全没有幂等机制。
- 读取运行中 DSH 实现目录得到 PATH_RESTRICTED（归档/特殊路径，no-follow）；父归档 stat 得到 OUTPUT_LIMIT。没有绕过、解包或修改。工作区 SDK 类型和原型测试不能替代运行中 Host 源码核验或集成验收。

## 2. 本轮已实现的边界

[不可配置的隔离闸门](<../../components/dsh-superagent/src/host-integration-gate.ts>)在三个正常插件 `apply` 的第一条语句抛出 `HOST_INTEGRATION_NOT_APPROVED`，早于 `machineOf`、Host/config 读取、`ctx.effect`、数据库创建、服务注册和轮询启动。主入口将 Runtime 改为闸门之后的动态导入，拒绝路径不加载该模块。

没有环境变量、用户配置、测试模式、触发正文或伪造 taskBoard 对象的放行开关。状态和阻塞理由均冻结；诊断状态不是授权凭据。恢复执行必须另经受审代码改动和系统验收。

**仅是正常插件激活路径防误启，不是任意代码调用或 OS 安全边界：**

- 不封 Runtime/Sessions 直接构造、AgentDelivery.send、Commands.run、runAsWorker、runFeishu 等深导入调用。
- 公开导出的 githubKind、feishuKind、backfillChat、pollThreads 等来源对象/辅助函数仍可被直接调用；拒绝 apply 不等于封闭整个库。
- [bundle patch](<../../components/dsh-superagent/cordis.patch.yml>)还会安装 worker/router preset。apply 拒绝不覆盖安装阶段，也不会撤销已有安装副作用；本轮没有安装该 bundle。
- 原有离线 Runtime 测试和旧激活正例保留，未新增生产可达的测试绕过，也未删除/跳过旧失败。上游 setup 保留但已在 [README](<../../components/dsh-superagent/README.md>)明确标为非授权参考。

## 3. 实测结果与证据

| 验证项 | 结果 | 含义 |
| --- | --- | --- |
| 修改前全量基线 | 1197 项：1155 通过、42 失败、0 pending/todo；退出 1 | 原型基线并非全绿 |
| 新增闸门专项 | **10/10 通过**；退出 0 | 三入口拒绝、Host/config 访问陷阱、空输入、环境变量、伪造批准、冻结诊断、Runtime 不加载 |
| 首轮修改后全量 | 1207 项：1157 通过、50 失败；退出 1 | 42 原失败 + 6 激活契约冲突 + 2 文档问题 |
| 修正文档后的最终全量 | **1207 项：1159 通过、48 失败、0 pending/todo；退出 1** | 原 1197 项无缺失，另有 10 新增项；42 原失败均仍失败，另 6 项仍失败 |
| 最终类型检查 | `tsc --noEmit` 退出 0 | 不是运行中 Host 的兼容性认证 |
| 最终构建 | `pnpm run build` 退出 0，产出服务端入口、声明与客户端 | 未安装、未热更新到现有 GUI；首轮构建曾耗时约 25 分钟并提示慢插件/CJS 建议，保留记录，不推断生产性能 |
| 实际编译产物 smoke | **3/3 拒绝**，Host/config 访问 0，Runtime 导入尝试 0 | 实测公开编译入口，不是只匹配源码文本；不含 bundle 安装和直接辅助函数调用 |
| 最终差异检查 | `git diff --check` 退出 0 | README 有 Git LF→CRLF 提示，不是测试通过证据 |

6 项新增失败位于 [主入口旧测试](<../../components/dsh-superagent/tests/index.spec.ts>)（3 项）和 [来源旧测试](<../../components/dsh-superagent/tests/sources.spec.ts>)（3 项）：它们仍要求成功启动、轮询，或先返回旧配置错误。现在隔离拒绝优先发生。**这解释行为变化，不把失败重新标成通过**；最终全量仍判失败。另 2 项文档问题已修复：错误类补齐 JSDoc，[链接校验](<../../components/dsh-superagent/tests/docs.spec.ts>)支持 Markdown 尖括号目标，没有放弃文件存在性检查。

42 项基线失败分布在 9 个测试文件：commands 4、deployment 5、docs 3、environment 6、prompts 1、runtime 1、service-script 15、sources 6、store 1。已观察到 `sh`/`env` 缺失等 Windows 不兼容，但**尚未逐项归因和修复，不能把全部 42 项都称作环境问题**。Unix 绝对路径校验、`sh -c`、Unix shim/systemd 假设仍需单独整改，不应靠安装工具或换运行账户掩盖。

证据入口：

- 逐项对比、失败信息和 SHA-256 清单（历史本机证据，未随公开包发布）：`gate_only_checks_pass=true`、`full_regression_pass=false`、系统 `NOT_APPROVED`；六项契约冲突仍列入失败，不从总数扣除。
- 原始基线（历史本机证据，未随公开包发布）、首轮修改后原始回归（历史本机证据，未随公开包发布）、最终原始回归（历史本机证据，未随公开包发布）均保留，不覆盖成绿灯。
- 新增专项原始结果（历史本机证据，未随公开包发布）、[专项测试代码](<../../components/dsh-superagent/tests/host-integration-gate.spec.ts>)。
- 最终构建回执（历史本机证据，未随公开包发布）、完整构建日志（历史本机证据，未随公开包发布）；首轮构建回执（历史本机证据，未随公开包发布）保留。
- 编译入口实测回执（历史本机证据，未随公开包发布）、实测脚本（历史本机证据，未随公开包发布）、对比脚本（历史本机证据，未随公开包发布）。

工具链使用 bundled Node v24.21.0，命令 PATH 显式优先 bundled Node；pnpm 按项目 packageManager 使用 11.7.0。依赖安装冻结锁文件并禁用 install scripts；没有授予运行时版本豁免或修改全局配置。

## 4. 真正 Host 接入的放行条件（能力要求，不是现有 SDK 方法名）

1. **唯一权威**：Host 分配/核验 Task、Run、激活来源及当前状态；Ticket 只做映射或展示，不再另建可决定执行与完成的权威账本。外部 record-external-outcome 不冒充 Host-run。
2. **效应前强制校验**：在所有本地/远端效应入口核验短期 Grant、epoch、lease、取消状态、任务/账户范围；仅会话启动前检查不够。unknown 必须先对账，不得盲目重发；远端需真实 fence/idempotency 或受控 reconciliation。CAS 不替代效应 fencing，请求 ledger 不替代业务幂等。
3. **可信计费与并发**：Host 的可信费用来源预留/结算 ¥20/任务、¥50/日（Asia/Shanghai），最多 2 个活跃任务、每账户 1 个，short 180s/file 1200s，瞬态重试最多 2 次。模型自报费用不能解锁预算。
4. **激活与恢复**：人工请求/goal 合法恢复/明确授权 schedule 的来源不可互相伪装；运行中重启、非空 goal、取消 ACK、长任务、outbox/未知效应需进程级实测，settle 不当作 kill。
5. **入口封闭**：真实命令、文件、网络、子代理、会话/后台作业与外部 CLI 必须受同一强制边界管控。一个插件前置检查不是 Host 全局 gate。

以上尚未在运行中 Host 实现并验收，剩余系统卡继续未完成。

## 5. 独立 worker 的最小方向与拒绝条件

建议独立低权限 Windows SID，运行**整个独立 DSH worker Host/profile/进程树**，由管理端认证 broker 分派获准 Action；中央 Host Task Board 仍是唯一 Task/Run 权威。当前 Sessions.ensure 不是远程 worker adapter，安装中 Host 的启动/数据根能力尚未核验。

- 先用新建空目录与合成资料；只分发显式批准文件，不复制整库、`.git`、历史和备份。worker 不得读取管理端 profile、凭据、原始记忆、身份 anchor、密钥或其他项目；最小 ACL 及回滚需具体审批。
- broker 以实际认证 SID 映射固定 principal，拒绝 worker 自报 JSON role。可信 launcher 采集 SID、elevation/integrity、profile、ACL、网络与 Run 绑定证据；UNKNOWN/缺失/过期均拒绝，不回退到当前 operator Host。
- 出口默认拒绝，覆盖 DNS/IP、IPv4/IPv6、重定向、loopback/LAN、子进程和旁路工具，并有独立观测和允许请求正控。代理环境变量或只限制一个 exe 不足；无法证明覆盖则选择独立 VM，不退回共享身份。
- 取消先撤销 broker 的新效应权限，再由 Windows Job Object/进程句柄终止进程树并取明确 ACK。超时保留 cancel_requested/blocked，不按完成处理，也不继续派发下一活任务。
- 凭据只通过本机安全输入/受控托管提供，不在聊天、提示词、明文 env 或报告传递。不获具体授权，不创建账户、不改系统安全配置、不连接真实网络。

## 6. 需要人的确认（不自动实施）

1. **隔离方向**：独立非管理员 Windows 账户 + 独立 Host/profile + 管理端 broker，还是独立 VM？账户可优先使用现有受控账户；密码不进聊天。确认方向不是创建未知账户或修改 ACL/防火墙的授权。
2. **目录与资料**：具体 worker root、读写白名单、保护目录、ACL owner 与回滚；先新空目录/合成数据，不默认接入真实资料。
3. **网络与凭据**：默认保持真实网络关闭。若需开放，另审准确 FQDN/端口/协议/动作/重定向范围、专用凭据和费用范围；文件访问不等于出云批准。
4. **变更与维护窗口**：先提出确定的系统变更清单/回滚，再确认 Host 维护重启窗口。前置隔离和接入条件未具备，不立即重启，也不启动替代 GUI 服务。

Hindsight 认证/TLS/隔离恢复/真实衍生物删除、历史云端保留及凭据轮换、P2 十完整样例/P0 全状态仍为独立未完成项。停端口或本轮原型测试不能代验。

## 7. Task Board 与前轮证据

权威父卡 `<INTERNAL_ID>` 保持未完成；系统闸门卡 `<INTERNAL_ID>` 保持 todo、不自动派发。有限交付卡 `<INTERNAL_ID>` 已通过 external outcome 如实记录为 done（外部执行记录 `<INTERNAL_ID>`），不是 Host-run，不把三入口防误启写成 Host 集成完成。

[第一轮报告](<../operations/整改闭环-2026-11-13.md>)、第一轮聚合证据（历史本机证据，未随公开包发布）中的 30 项控制、27 项记忆和 10 项交付验证器测试，是此前有时间戳的局部/离线结果。本轮未重跑，也不重复计入新增测试，未改写第一轮冻结证据。
