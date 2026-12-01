# 模型路由（角色优先三模式 · 离线）

> 状态：**可运行（离线）**。纯 Node 标准库，无运行时依赖；分层方案源需自行提供。

## 文件

- `lib/`：路由策略（route-policy）、三模式客户端、能力/执行/任务分流、分层分类（tiers）。
- `scripts/build-runtime.mjs`：按当前 `lib/` 内容生成唯一 runtime 目录，并回写 `package.json`
  的 `main`/`exports`。改完 `lib/` 后必须重跑一次。
- `test/`：离线单测；`smoke.mjs` 实测 **FAILED**（与 sibling `components/dsh-superagent`
  隔离/apply 守卫的已知历史不兼容），`modes-client.mjs` 因 sibling 依赖（jsdom/react）
  未安装标 NOT_TESTED，均不联网安装。
- `cordis.patch.yml`：**示例配置**，provider/model 只是示例占位。

## 配置

- 模型分层方案源：环境变量 `DSH_MODEL_TIER_SOURCE`（未配置时空默认，`loadModelTiers`
  安全返回 `note: "not configured"`，不会 `fs.stat` 空值）。

## 离线自测

```bash
node test/route-policy.mjs
node test/ai-assistant.mjs
node test/ai-jobs.mjs
node test/execution.mjs
node test/migration-cli.mjs
```

## 安装前审查

`cordis.patch.yml` 中的 provider/model 只是示例；安装前必须按自己的授权修改。
**目录可见 ≠ 运行健康**：未完成授权/环境核对前不要直接启用。
