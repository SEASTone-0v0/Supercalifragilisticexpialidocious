# 大统领 · DSH 核心五件套

给 DSH 装上一套开箱即用的个人总管底座：把**根会话身份与交接、Task Board S00–S12、三档模型路由、四道安全护栏、分层自学习记忆**收进同一份配置。运行环境要求 **Python ≥ 3.12**（Windows PowerShell），所有私人数据留在 `DSH_CHIEF_HOME`（默认 `~/.dsh-chief/`），绝不入仓。

## 五件套一览

| 模块 | 路径 | 职责 |
| --- | --- | --- |
| 身份与接班 | `runtime-components/dsh-chief-identity` | 仅向根会话注入身份卡（768 B）、交接卡（2304 B）、习惯表（2304 B）与短技能索引（768 B），总上限 6 KiB |
| 三档路由 | `components/model-routing` | 提供 `dispatch_tier`（及兼容别名 `role_subagent`），按 `fast` / `code` / `deep` 派工与启动前自动降级 |
| 全局护栏与记账 | `runtime-components/dsh-global-watch` | 保护路径与跨区写拦截（含 `apply_patch`）、改前自动备份、同错熔断、Hindsight 禁入、父卡 `done` 软门禁、LLM 流式记账 |
| 记忆墓碑 | `components/memory-tombstone` | 本地 SHA-256 墓碑台账与 `safe_ingest.py`，防止已删事实召回复活 |
| 本地执行器 | `runtime-components/执行器` | 习惯/短技能写入（`chief_learn.py`）、晨检对账（`morning-scan.py`）、账单统计（`budget-report.py`）、外部 CLI 运行器（`runner.py`） |

## 从旧本机环境无痛迁移 3 步曲

1. **初始化个人目录并填写配置**
   - 执行初始化（不会覆盖已存在的个人文件）：
     ```powershell
     python -B tools/install_local.py init
     ```
   - 打开 `DSH_CHIEF_HOME/config.json`，必填 `identity`、`workspaces.roots`（登记允许写入的工作区根目录）与 `routing.tiers`；旧习惯与交接笔记可迁入 `habits.md` 和 `handoff.md`。

2. **生成受管插件包并接入 DSH**
   - 同步受管插件包并通过官方 `dsh plugin add "link:..."` 挂载（若已停用旧同名插件请先移除旧挂载；无全局 `dsh` 命令时按脚本输出的 3 条命令在 DSH 环境执行）：
     ```powershell
     $plugins = Read-Host "本地插件暂存目录"
     python -B tools/install_local.py sync --dsh-plugins-dir $plugins --mode junction
     python -B tools/install_local.py verify --dsh-plugins-dir $plugins
     ```

3. **开启子代理模型授权并做首次晨检**
   - 在 DSH 设置中开启「子代理模型选择（Subagent Model Selection）」，把 `routing.tiers` 用到的模型加入允许列表，重启 DSH。
   - 执行一次晨检确认读写畅通：
     ```powershell
     python -B runtime-components/执行器/morning-scan.py
     ```

## 日常怎么用

- **三档派活**：在 DSH 中调用 `dispatch_tier`（必填 `tier`=`fast|code|deep` 与 `prompt`，可选 `description` / `cwd`；兼容入口 `role_subagent` 仅接受三档名）。调外部 CLI 可用 `python -B runtime-components/执行器/runner.py run --backend kimi|codebuddy --prompt "<任务>" --workdir "<目录>"`（支持 `--timeout`、`--allow-write` 及 `kill --pid`）。
- **记习惯 & 存短技能**：
  ```powershell
  $learn = "runtime-components/执行器/chief_learn.py"
  python -B $learn habit upsert --category 交付 --trigger 验收 --rule 附验收回执
  python -B $learn habit upsert --category 交付 --trigger 独立验收 --replace 验收 --rule 附验收回执
  python -B $learn habit upsert --category 交付 --trigger 独立验收 --delete
  python -B $learn playbook register "<短技能文件.md>"
  ```
  > 习惯表上限 25 条 / 2304 B；短技能仅在父卡达 S11 `done` 且用户确认后登记（≤60 行，上限 20 条）。超限返回退出码 `3`，需先合并旧条目。
- **晨检、查账与发版自查**：
  - 晨检对账：`python -B runtime-components/执行器/morning-scan.py`（仅刷新 `handoff.md` 的 `<!--auto:begin-->`～`<!--auto:end-->`，手动内容原样保留并备份至 `handoff.md.prev`）
  - 环境体检：`python -B tools/install_local.py doctor`（一站式核验 Python 版本、个人目录配置、DSH 插件挂载完整性与最近晨检产物，异常项直指修复建议）
  - 备份速查：`python -B tools/install_local.py backups`（按时间倒序列出本地影子备份快照的短 ID、文件名、体积与校验状态，仅显脱敏元信息）
  - 一键恢复：`python -B tools/install_local.py restore <快照ID>`（先校验配对 `.sha256` 完整性，再将目标文件安全回滚至指定快照，恢复前自动留存当前副本）
  - 当日账单：`python -B runtime-components/执行器/budget-report.py`
  - 发版防泄密：`python -B tools/verify_release.py --check`（另支持 `--staged` 与 `--history`）
- **本地管家看板（零后台纯静态）**：
  - 执行 `python -B runtime-components/执行器/morning-scan.py` 后，将在看板同目录生成仅含元数据与脱敏摘要的 `board-data.js`（绝不写入正文与敏感词）。
  - 双击打开 `管家看板.html` 即可离线查看交接焦点、S00–S12 软门禁体检、日度成本路由与 6 KiB 记忆防线；尚未生成数据时自动进入示例演示模式。

## 延伸文档

[S00–S12 任务流转规程](docs/SOP-S00-S12.md) · [底座接口与覆盖边界](docs/BOUNDARIES.md) · [记忆删除防护 SOP](components/memory-tombstone/删除防护SOP.md)
