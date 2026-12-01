# 安全红线（SECURITY）

## 绝对不得进入本公开包

- 个人画像、真实决策、交接/任务进度、会话原文、巡检事件、profile/状态快照、凭据、
  运行日志、sqlite、jsonl/zstd、venv/node_modules、二进制、第三方 CLI、缓存、真实影子运行记录。
- 真实 `session-<UUID>`、任务板卡片 ID、工作区私人名称、昵称、私有绝对路径、私钥、
  GitHub/sk 高置信 token 形态。
- `.env`、`.git`、`node_modules`、`__pycache__`、`*.sqlite`、`*.jsonl`、`*.zstd`、`*.log`、
  `*.exe`、`*.dll`、`runs/`、`test-runs/`、`artifacts/`、`backups/`、`tmp*` 等违禁物。

`tools/verify_release.py` 会逐文件清单 + SHA256（写 `manifest.sha256`）并阻断上述内容；
上传前必须运行且通过。

## 敏感组件风险

- **components/global-watch**：事件层骨架会把事件元数据落盘 JSONL；日志可能含敏感会话信息，
  安装启用前必须自审输出目录，勿把落盘文件提交到公开仓库。资产写入守卫仅在显式配置
  `DSH_GLOBAL_ASSET_MARK` 后启用；它是路径字符串级骨架，真实 Host 拒绝语义与旁路均未验收。
- **components/external-runner/read_session.py**：敏感正文导出工具，只接收命令行路径，
  不含任何真实会话 ID；运行会读出会话正文，注意隔离。
- **components/memory-tombstone/b2_verify.py**：会写 daemon bank 与 `b2-evidence-*` 证据，
  勿在发布包环境直接运行。

## 边界声明

本包是公开源码/配置/规程合集，**不构成**任何已验收上线的自治系统。任何安装/启用插件、
连接外部账号、执行真实副作用，都必须另行授权与自审。
