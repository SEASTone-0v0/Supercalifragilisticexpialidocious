# 记忆删除防护（流程入口约束 · 实验）

> 状态：**实验 / 流程约束**。仅防护**经由 `safe_ingest` 入口**的重导；直接调用 Hindsight API
> 或 `hindsight_ingest_document` 工具可绕过；衍生页/观察/缓存的删除联动为**未测项**。
> 不含真实 tombstone 台账（台账运行时生成，被 `.gitignore` 排除）；`b2_verify.py` 会写 daemon bank 与 `b2-evidence-*`，
> 勿在本环境直接运行。

## 文件

- `safe_ingest.py`：`register_tombstone()` 登记删除，`safe_ingest()` 重导前查台账（命中拒绝）。
- `b2_verify.py`：复现反例 + 防护回归（合成 bank，可重跑；**会写 daemon bank**）。
- `删除防护SOP.md`：删除/重导流程与边界声明。
- `tombstone-ledger.json`：**运行时生成**，被 `.gitignore` 排除（不入库，不含真实台账）。
- `test_tombstone.py`：离线单测（mock raw_retain / 临时台账）。

## 运行（离线，不跑 b2_verify）

```bash
python -B -m unittest -v test_tombstone
```

## 边界（如实声明）

1. 只防护经 `safe_ingest` 入口的重导；直接 API / 工具可绕过，属流程约束非系统强制。
2. Hindsight「逻辑删除」不等于物理清除；本机制防的是召回层事实复活，不承诺介质擦除。
3. 台账仅本地保存、不存原文；台账丢失 = 防护失效（已知依赖）。
