# R03/R04 最小从属动作控制器（离线模块，不是 Host Task Board）

## 交付与运行

仅 Python 3.12 标准库；不安装依赖，不联网，不调用 Host/服务、真实外部账号、调度器或秘密。部署配置的唯一来源是 [policy.json](<policy.json>)；[controller.py](<controller.py>) 的常量仅是不可放宽的 schema/安全上界，默认实例每次读取该策略文件。版本是规范化 JSON（键排序、紧凑、UTF-8、无 NaN）的 SHA-256；文件原始字节 SHA-256 另记在证据中。

在工作区根目录运行：

```powershell
& 'python' -B components/action-control/run_tests.py
# 标准 unittest 入口（不额外生成 evidence）：
& 'python' -B -m unittest discover -s components/action-control -p test_control.py -v
```

[run_tests.py](<run_tests.py>) 运行 [test_control.py](<test_control.py>)，产出 evidence.json（历史本机证据，未随公开包发布）：真实运行时间（UTC 和 Asia/Shanghai）、逐项 PASS/FAIL/ERROR/NOT_TESTED、观测值、子进程退出码、策略版本、源码/策略/README 字节指纹、未测门槛。任何断言或清理失败都会非零退出，不把它改写成成功。首轮 28 项中 27 项因 Windows 文件句柄未关闭导致清理 ERROR，原始失败证据保留在 evidence-initial-failure.json（历史本机证据，未随公开包发布）；已修复为显式关闭 SQLite 连接，不忽略清理错误。首轮失败遗留的独立 `test-runs/case-*` 合成数据库保留为历史调试样本，不是最新规则或生产台账；后续通过的用例会正常清理其各自目录。

## 只保留从属事实，不多头写真相

数据库中**没有 Task 状态表、Board 列或 Host 完成写回**。`run_refs(task_id, run_id)` 只引用调用者提供的现有 Host ID，保存不可变输入摘要、策略版本、预算池和动作门禁/lease。`bind_run` 不核实 ID 真实存在、不创建 Host task、不证明 Host 正在运行。调用方将来必须由受信 Host 适配器提供真实 ID 与授权；当前未集成，因此所有真实适配器默认拒绝。

| 概念 | 本模块承载 | 与 Host/验收的关系 |
|---|---|---|
| Task / Run | 仅 Host task_id/run_id 引用、输入 hash、策略 hash、局部 activation_ref | Host 唯一权威；不创建第二套任务生命周期 |
| Grant | 输入/目标/策略/action/resource/expiry/revoked/authorization_ref，另绑定 task/run | 本地合成授权记录，不是人类身份或 Host goal 授权证明 |
| Action | 稳定 operation_key、全参数 fingerprint、attempts、intent、receipt | action 状态不代表 Host Run 结果 |
| Artifact | 本模块仅合成 sink 回执及证据指纹；不实现一般文件产物工作流 | 没有“产物存在 + 验收 + 证据 => Host done”的自动声称 |
| Event / Outbox | 结算事务内生成稳定 event_key，持久待投、claim、重试、死信 | 仅独立本地合成 sink；不发通知、不更新 Host |

业务 draft/ready/running/verifying/done/waiting_user/blocked/paused/cancelled 与 Host backlog/todo/running/done/failed **不作自动映射**。局部 gate 是 `inactive/active/cancel_requested/stopped`；unknown 是**动作回执未知**而非 Host blocked。`finish` 只释放预算/关闭局部门禁，不是 Host done；`acknowledge_stop` 只记录受信模拟执行器 ACK，不是 `settle`、进程终止或 OS 停止证明。

## 强制执行的规则

- 金额全为整数“分”，拒绝浮点、bool 和负值。单 task（跨其所有 run）`spent + held <= 2000`；Asia/Shanghai 当日所有 run 的 `spent + held <= 5000`。预算预留、分配、结算、释放均在 SQLite `BEGIN IMMEDIATE` 内。
- 一个模拟部署须共用**同一**控制数据库；多个独立测试目录是独立实验，不声称跨数据库/Host/机器的全局限额。
- 最多 2 个有有效 lease 的活跃 task；同 task 不允许多个活跃 run；同账号 1 个。取消无 ACK 时，在 lease 到期前继续占并发位，预算一直保留。lease 到期不是 OS 已停止证明，只保证旧 epoch/owner 提交被拒。
- 首次显式 activate 开始不可延长的墙钟：short 180 秒 / file 1200 秒；renew 与重激活不重置 started/deadline。这里限制**动作提交权**，不宣称杀掉任意计算进程。现代 Asia/Shanghai 用显式 UTC+08，持久时间为 UTC Unix 秒；不依赖 Windows tzdata。
- run 绑定预留日；跨上海午夜不接受新副作用（包括旧 run 的提交/重激活）。须核对/取消/释放，再使用新的真实 Host run 引用，不把昨日预留静默转到今日。晚到回执仍归原预留日；当前合成 sink 即时提交，不模拟跨日远端账单。
- 重试最多 2 次（初次 + 2 次 = 3 次）。只有明确未发生的拒绝，或可靠查询 not_found 后才可重试。`inflight/unknown` 绝不盲发；查不到服务则保持未知、保留预算，宁可停住。
- Grant ID 不可改写或撤销后复用；prepare 和实际提交前逐项重验。operation_key 不含 attempt/epoch，跨 attempt 稳定；同键换 payload、quote、grant、target、resource、task/run 任何参数均拒绝。
- lease = 单调递增 epoch + owner（每个控制器实例新 UUID）+ expiry。重开数据库不接管 lease；只有明确调用 activate、现有 lease 已过期且门禁允许才获取新 epoch。activation_ref 只是受信调用方引用，不认证人类。
- 持久 intent 先提交，再在一个 SQLite writer 锁内执行最后的 lease/Grant/预算相关门禁、合成副作用与结算。撤权/取消和这个门禁按同一写锁线性化：已进入提交临界区的动作可能先完成；**取消/撤权调用提交返回后**新动作数为 0。取消请求不是可抢占地撤销已发生的副作用。
- 控制 DB 与 sink DB 独立（不是假设二者能跨库原子提交）。进程在副作用前/后退出均留下 durable inflight，恢复时先查询 sink。副作用后本地回滚由回执补结算，不重发。
- 回调三次只结算一次、计费一次、产生一个事件。回调载荷不能单独证明成功，必须与独立 sink 的持久回执核对。
- outbox event_key 为 `operation:{operation_key}:settled`，与结算同事务生成。投递前持久 claim/attempt，最后发送门禁再核对 claim；崩溃后 claim 未到期不抢发，到期先查持久 sink。已发生只 ACK；not_found 才回到待投；查询不可用保持 unknown、不重发。已知失败按有上界指数退避（2/4/8 秒，最大 60）最多 3 次，之后 dead；持久 dead 无自动清零重试。

## 接口与最小调用顺序

所有数据库路径必须是本模块 `test-runs/<独立运行目录>/<文件>`，父目录先存在。`resolve` 后越目录和不在独立子目录的路径被拒。它是应用层路径检查，**不是**对同 OS 账号恶意代码/符号链接竞态的权限隔离。除这些临时合成 SQLite 文件和证据外，不开放整个工作区、用户画像或任意文件产物。

仅接受**精确** `PersistentSink` 类型，不接受 duck-typed callable/真实适配器。sink 固定为控制数据库同目录的独立 `sink.sqlite`，不能换库后把旧结果当作不存在。sink 的一个 committed `effects(kind,operation_key)` 行就是一次合成计数副作用，有独立幂等键/参数摘要/回执；`count('action')` 与 `count('event')` 可查。`fail_before` 和 `query_available` 是测试故障开关；没有 HTTP、SMTP、文件执行或云适配器。

```python
# 从本目录导入；仅展示接口。先创建 test-runs/<独立运行目录>。
from pathlib import Path
from controller import Controller, PersistentSink
import time

run_dir = Path(__file__).resolve().parent / 'test-runs' / 'demo-unique-run'
run_dir.mkdir(parents=True, exist_ok=False)
c = Controller(run_dir / 'control.sqlite')
sink = PersistentSink(run_dir / 'sink.sqlite')
# 以下 Host IDs/授权引用在离线演示中是合成标记，不能伪称 Host 存在。
c.bind_run('synthetic-task', 'synthetic-run', {'input_version': 1},
           'synthetic-account', kind='short', reserve_cents=100)
c.issue_grant('synthetic-grant', 'synthetic-task', 'synthetic-run', 'counter',
              'synthetic_increment', 'synthetic://local/counter',
              time.time() + 120, 'synthetic-authorization-record')
epoch = c.activate('synthetic-task', 'synthetic-run', 'synthetic-manual-activation')
c.prepare('stable-operation', 'synthetic-task', 'synthetic-run', 'synthetic-grant',
          'counter', 'synthetic://local/counter', {'delta': 1}, 100, epoch)
c.execute('stable-operation', epoch, sink)
assert sink.count() == 1
c.finish('synthetic-task', 'synthetic-run')  # 不修改 Host
```

恢复顺序：`Controller` 重开 → `inspect` 读事实 → `reconcile(key,sink)` 核对（可在撤权/过期/取消后做，不发送）→ 若 retryable 且仍获授权，再显式 activate 获新 epoch → execute。unknown 不执行。取消顺序：`request_cancel` 得到新 cancel_epoch → 受信执行器提供停止 ACK → `acknowledge_stop` → 所有在途动作 reconcile → `finish`。无 ACK 永远保留 cancel_requested，不用过期当取消完成。通知当前只写本地 outbox；`notification_mode=local_outbox_only`、`external_notifications_enabled=false`、`quiet_hours=null` 为不可放宽的枚举约束。用户未确认静默时段不构成任何外部通知授权；本模块也不声称已发送 this_session 消息。

## 回归范围与未测闸门

真正的 [crash_worker.py](<crash_worker.py>) 子进程在 durable intent 后/合成副作用前 `os._exit(71)`、独立 sink commit 后/本地结算前 `os._exit(72)`、outbox sink commit 后/ACK 前 `os._exit(73)`。父进程检查准确退出码、重开两个 SQLite、`PRAGMA integrity_check` 和独立 sink 实际计数；不是只返回条件值的纸面 mock。并发用 barrier 同时启动线程竞争独立连接，包括当日/单 task 预算、2 活跃上限、同账号单并发、重复 operation；另由 [race_worker.py](<race_worker.py>) 启动两个真实独立进程，同步放行后抢占同一日预算，一个成功、一个预期拒绝（退出码 10）；还覆盖提交中的撤权/取消串行化、旧 epoch、无自动激活、三次回调、未知结果、取消 ACK/无 ACK、outbox 稳定键/退避/有界重试。

以下均 **NOT_TESTED / 未实现集成，不放行**：

1. Host Task Board 真正 CAS/状态映射/调度/goal 人类激活/Host 重启/服务 kill；不把模块测试标为 Host T01–T15 全过。
2. Host 权限、同一 OS 用户直接改 DB/调用 sink 的绕过、文件 ACL/网络隔离/进程强制终止；本模块不提供安全沙箱。
3. 真实外部账户端 fencing、不可逆副作用、远端 not_found 的最终一致性、认证和密钥流程；当前合成 sink 的可靠查询不能外推。
4. 跨机器或独立控制 DB 的预算/账号全局约束；实际模型账单、网络消费与外部成本预留集成。
5. 一般文件 Artifact 生成/验收、P2 十样例、P4 真实钩子/隐私/恢复，以及 P0 断网/睡眠/注销/在线边界。

模块通过不代表 P1 工程契约全放行，更不改变 P3/P4 继续不通过的结论。它提供可运行、可故障注入、诚实可复查的最小控制核心，后续只有在受信 Host 与外部执行器边界各自通过后才能考虑真实副作用。
