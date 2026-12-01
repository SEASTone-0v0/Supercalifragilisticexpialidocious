# 实测范围（VALIDATION）

> 本文件记录**当前实际运行过**的验证范围与结果；未运行的项如实标 NOT_TESTED。
> 精确 pass/fail/not_tested 计数见仓库外 `build-test-summary.json`（不在公开包内）。

## 已运行（离线，无依赖）

- `python -B -m unittest discover -s components/action-control -p test_control.py -v`
- `cd components/memory-governance && python -B -m unittest -v test_adapter`
- `components/memory-tombstone` 新增离线单测（同 docid/同内容 hash 拒绝、未命中不阻断）
- `components/global-watch` 新增 Node 测试（5 个 handler、临时目录、JSONL 落盘、已配置 deny/allow、未配置放行且不写资产日志）
- `node components/model-routing/test/{route-policy,ai-assistant,ai-jobs,execution,migration-cli}.mjs`
- `node apps/weekly-planner/逻辑验证.cjs`
- 修改过的 JS `node --check`；Python `compileall -B`（不残留 pyc）
- `python tools/verify_release.py`（SHA256 清单 + 私有串/违禁物/链接校验 + `--check` 回读比对）
- `python tools/test_verify_release.py`（verifier 自回归单测，离线）

## FAILED（历史隔离不兼容，如实保留）

- `components/model-routing/test/smoke.mjs`：实测 exit 1（`systemPromptContexts.length === 1`
  断言不成立，sibling dsh-superagent 当前 lib 注册 0 个）；已知 legacy/apply 守卫不兼容，
  不为通过而解除隔离。

## NOT_TESTED（如实声明）

- `components/dsh-superagent` 全测试：当前无依赖，未运行；保留已知 quarantine legacy 不兼容说明。
- `components/model-routing/test/modes-client.mjs`：sibling 依赖（jsdom/react 等）未安装，
  未联网安装，标 NOT_TESTED。
- 浏览器端验收（周计划 22 条浏览器验收、superagent 面板 UI）未运行。
- 真实 Host / 外部账号 / 影子运行 / 生产放行：全部未测。
