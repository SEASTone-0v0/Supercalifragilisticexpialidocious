# 记忆删除防护 SOP（B-2 整改 · 2026-11-20）

> 关联：DR-004（路线选项一）/ 整改方案 A-3 / B-2 整改。
> 原反例（P4 案例报告 §3 反例②）：Hindsight 删除文档后，旧备份重导使事实复活；
> 产品层无删除台账、无恢复前 tombstone 自动重放。本 SOP 提供**可验证的流程级规避**。

## 1. 机制组成

| 组件 | 位置 | 作用 |
|---|---|---|
| 删除台账 | `tombstone-ledger.json` | 记录 bank / document_id / 内容 sha256 / 删除时间 / 原因（不存原文） |
| 防护工具 | `safe_ingest.py` | `register_tombstone()` 登记；`safe_ingest()` 重导前查台账，命中拒绝 |
| 验证脚本 | `b2_verify.py` | 复现反例+防护回归（合成 bank，可重跑） |
| 证据 | `b2-evidence-*/summary.json` | 每次验证的布尔检查结果 |

## 2. 删除流程（必须按序）

1. **登记**：`register_tombstone(bank, document_id, 原文, reason)`。
2. **删除**：Hindsight `DELETE /v1/default/banks/{bank}/documents/{document_id}`。
3. **验证**：`recall(bank, 针对该文档关键事实的查询)` 确认不再命中。

## 3. 重导 / 恢复流程（强制入口）

- **任何旧备份重导、批量恢复、跨会话文档再入库**，必须经 `safe_ingest(bank, document_id, content)`：
  - 台账命中（同 document_id 或同内容指纹）→ **拒绝**，返回 tombstone 信息；
  - 未命中 → 正常 retain。
- **禁止**为绕过拦截而改 document_id：指纹按内容 sha256 判定，改 id 仍会被拦。

## 4. 边界（如实声明，不夸大）

1. 本机制只防护**经由 safe_ingest 入口**的重导。直接调用 Hindsight API、
   `hindsight_ingest_document` 工具不经过台账——这些入口的日常新文档 ingest 不受限，
   但**重导旧备份前必须先查台账**（本 SOP 属流程约束，非系统强制）。
2. Hindsight 的"逻辑删除"不等于物理清除（数据库层仍可能有残留）；本机制防的是
   **事实在召回层复活**，不承诺存储介质级擦除。
3. 现行配置（retainSessions/autoSeed/codebaseSurvey/gitIngest 全关）已消除自动重导通道，
   剩余风险只有人工重导——正是本 SOP 的覆盖对象。
4. 衍生页/观察/缓存的删除联动仍为**未测项**（原案例报告 §2 已登记），不在本机制承诺范围。

## 5. 台账维护

- 台账仅本地保存，不入 Hindsight bank、不上云。
- tombstone 不存原文，只存 sha256 指纹与元数据。
- 台账本身需备份（随工作区目录备份策略）；台账丢失=防护失效，属已知依赖。
