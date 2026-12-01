# 离线资料授权 / 删除恢复适配器（R02 / R05）

这是**新建、可运行、Python 标准库限定的适配器**，不是 Hindsight 原生修复。只使用合成项目、虚构资料和公开的合成完整性 key；不连接 Hindsight、不启动 HTTP 服务、不装依赖/插件、不修改 Host、不读真实画像/凭据、不真实出云。P0/P1/P3/P4 的生产验收状态不能因本适配器测试通过而升级。

## 快速运行

从工作区根目录运行 PowerShell：

```powershell
$py = 'python'
& $py -B components/memory-governance/run_tests.py
& $py -B components/memory-governance/demo.py
# 仅 unittest（不刷新 evidence.json）
Push-Location components/memory-governance
& $py -B -m unittest -v test_adapter
Pop-Location
```

测试运行器生成 evidence.json（历史本机证据，未随公开包发布）（最后一次执行）、逐项 UTC 起止时间/结果/耗时、Python/SQLite 版本、源码/fixture/策略/SQLite/原始日志 SHA-256；每次独立证据和实际 SQLite 文件保存在本模块 `artifacts/run-*` 下。失败时退出码非零，不把异常当“无资料”。演示创建独立 `artifacts/demo-*`，输出正向捕获/拒绝/恢复后行数，不输出被拒绝的正文。

源码：[adapter.py](<adapter.py>)；测试：[test_adapter.py](<test_adapter.py>)；证据运行器：[run_tests.py](<run_tests.py>)；演示：[demo.py](<demo.py>)；受信测试 bootstrap：[fixture_support.py](<fixture_support.py>)；纯合成输入：[synthetic_bundle.json](<fixtures/synthetic_bundle.json>)。

## 受信根与安全边界（必须先读）

- 受信 bootstrap 决定配置路径、配置 SHA-256 pin、存储根路径，并调用 **`Adapter.bind(verified_principal)`**，仅将固定身份的 session/handle 交给对应 worker 请求路径。session 的 read/export/delete 等方法**不接收 principal/role/permissions 字段**，也不暴露 bind；传入这些字段或额外的 manager 位置参数直接 TypeError，跨项目/管理员动作仍依据受信配置拒绝。角色、项目白名单、操作、分类权限均来自 pinned 配置。**不得把 Adapter、其 bind 或接受 principal 的底层控制面方法暴露给 worker**；后者仅留给受信 bootstrap/维护与故障注入测试。
- **本交付并没有验证任何真实身份。** bind 的身份由受信 bootstrap 提供，不是从 worker 请求 JSON 中取；网关须只开放 session 的明确白名单方法，不能用反射暴露私有字段/底层 Adapter。session 的 Python 私有成员和不可变属性仅防普通接口误用，不抵抗恶意 Python 反射、`object.__setattr__` 或任意同进程代码。若调用者能访问控制面、任意冒充 `manager` 调用 bind、重新构造 Adapter、改代码/配置、直接打开 DB/端口，它就可以绕过适配器。这不是 OS 鉴权/隔离；不抵抗同一 OS 账号。生产使用需要另行落地身份绑定、独立服务账号/文件 ACL/端口限制与隔离，并重新验收。
- 受信配置 pin 不能来自不可信请求。合成 bundle 仅用于测试 bootstrap，实际 Adapter 从不接受 bundle 或调用者正文来推断分类；策略中的 `(project_id, doc_id, version, sha256, classification)` 审批清单才是权限依据。worker 只能导入已批准且正文哈希精确相同的版本，不能用“工作资料”自标降级画像/secret。
- policy 每次操作重新核对 pin；意外配置变动 fail-closed。合法换策略由受信 bootstrap 给新对象传新 pin；缓存命中仍重新授权。该接口不提供在线权限变更 API。
- 完整性机制是独立 SQLite 删除台账的连续 HMAC 链 + 台账之外签名 anchor（store ID、seq、head、open/closed）。它检测台账缺失、损坏、内容改写、截断以及台账单独回滚；公开合成 key 不是生产凭据，也不能阻止恶意同账号重签。**同时回滚/替换整套受信 key、policy、anchor 和 ledger 不在保证内**；需要生产外部信任锚/不可回滚存储才能解决。
- “删除”指本适配器在线原文、衍生引用和缓存的逻辑移除，不保证 SQLite 空闲页物理擦除，不抹除离线旧备份/已返回给调用者的副本/云日志；旧备份必须经过恢复闸门才可读。

## 授权矩阵与数据流

显式不透明项目 ID `project-alpha-001` / `project-beta-002` 的 display_name 故意同名；不按目录 basename、bank 名称、前缀或显示名路由，也不声称已实现真实 worktree 检测。

| 分类 | local | cloud |
|---|---|---|
| work-approved | 主体须有项目/操作/分类权限 | 同样重验，允许后仅写本地 RecordingSink |
| local-profile | 主体须有相应权限 | 无条件拒绝，即使 manager |
| secret | 仅配置明确允许的主体可本地读取 | 无条件拒绝，即使 manager |

源 document → 精确项目/身份/版本/分类授权 → 本地返回，或 → **本地 RecordingSink（假云出口）**。没有网络传输器。page 由授权源正文确定性拼接，保存逐源 project/doc/version/hash；每次 read/export（包括持久 cache 命中）都重验**全部源**的当前存在、精确版本/哈希、项目权限、分类、目的地。一条源不满足就整页拒绝，不部分返回、不先 emit 再验证。page 不接受任意调用者编写的派生正文。

## API（均为同进程 Python 方法）

```python
# 以下参数由受信 bootstrap 配置，不是普通 worker 请求字段：
a = Adapter(root, trusted_policy_path, trusted_sha256_pin)
# 只有首次受信部署调用；非空安装目录拒绝，不能用于“修复”缺台账：
a = Adapter.provision(empty_root, trusted_policy_path, trusted_sha256_pin)

# 受信 bootstrap 已验证身份后才执行；不能由 worker 请求选择这个字符串。
worker = a.bind('worker-alpha')
manager = a.bind('manager')  # 只留给受信管理路径，绝不交给普通 worker。

# 公开 worker 请求面：没有 principal/role/permissions 参数，也没有 bind。
worker.import_document(project_id, doc_id, version, approved_body)
worker.read_document(project_id, doc_id, version, destination='local')
worker.export_document(project_id, doc_id, version, destination='cloud')
worker.create_page(project_id, page_id, [[source_project_id, doc_id, version], ...])
worker.read_page(project_id, page_id, destination='local')
worker.export_page(project_id, page_id, destination='cloud')

# manager 专属：worker 调同名方法也被拒绝，不能额外传 manager 冒充。
manager.delete_document(project_id, doc_id)
manager.backup('before-delete')
manager.restore('before-delete')
# restore/replay 失败后的显式维护（仍须有效台账与 manager）：
m = Adapter(root, trusted_policy_path, trusted_sha256_pin, maintenance=True)
m.bind('manager').recover()
```

`Denied`=拒绝、无正文；`NotFound`=已授权查找但原文/页已不存在；`IntegrityError`=服务不可用/状态不可信、拒绝一切资料返回，不返回空结果伪装成功。仅备份名称是文件接口的一部分，要求受限 ID；`../`、反斜杠、盘符、绝对路径、编码斜杠拒绝。没有 worker 任意 read_file/import_file 接口。root/policy_path 是受信配置而非用户路径，文件 ACL 和 symlink/reparse 抵抗不在这里提供。

## SQLite 删除与恢复协议

1. 文档库持久保存原文、精确来源、衍生页和 cache；另一个 SQLite 文件仅保存删除事件（project/doc 稳定身份、所有版本范围、删除时已知版本与哈希、操作者、UTC），不保存正文。备份只备份文档库，不能把删除历史覆盖回旧值。
2. 所有存储操作先取得独立 `state.lock` 的跨进程 OS 文件锁（Windows `msvcrt.locking`），再取得删除库 `BEGIN IMMEDIATE` 并校验整条事件链/anchor，然后才打开原文库。OS 文件锁覆盖整次操作，**跨越 ledger commit → anchor closed → 清理 → anchor open 的完整窗口**，防止两个进程删除不同 doc 时覆盖 anchor；进程退出由 OS 释放锁，但 closed 状态持续存在。运行时不重建缺失的锁文件（缺失也 fail-closed）。禁止 `rwc` 自动建库；缺台账、缺 anchor、损坏、篡改或链尾不匹配都 fail-closed。
3. 管理者删除先提交独立台账，再置持久 closed gate，清理全部该项目 docid 的版本及引用它们的页/来源/cache，提交后才 open。重复删除幂等；worker 或 manager 都不能通过改版本重导已撤销 docid；同文异 docid 的独立资料不按词串误删。
4. 管理者恢复先置独立 anchor 为 closed，再执行真正的 `sqlite3.Connection.backup` 复制旧备份，验证同一 store ID，完整重放删除事件，删失效/悬空源页以及持久引用/cache，原文事务提交后才把 gate 置 open。
5. 构造新对象和每次读取也重放，**不信任备份自带 applied watermark**。恢复失败保留 closed gate，普通新对象也打不开；只有显式维护重放成功才可 reopen。台账缺失/损坏不能由 recover 忽略，不能当空台账。
6. 独立 OS 锁串行化正常并发，但删除库提交与 anchor 文件原子替换之间仍不是跨文件事务；若在窗口故障，会形成不匹配并拒绝服务，这是刻意偏安全的可用性损失。不会自动重建/覆盖可信历史。`synchronous=FULL` 和文件 fsync 不等于已验证掉电/磁盘故障耐久；未做此类验收。

## 测试范围与修复记录

[test_adapter.py](<test_adapter.py>) 覆盖跨项目允许/拒绝、未知 principal/自报权限、画像/secret 云出口拒绝、混合源页与缓存重授权、路径穿越、同名项目显式 ID、分类降级/正文篡改拒绝、管理员删除、跨版本重导拒绝、同文独立身份不误删、独立对象见撤销、真实 SQLite backup/restore/reopen、新旧库来源不符、台账缺失/损坏/篡改/截断/回滚、anchor 缺失/篡改、SQLite 触发器制造真正重放失败后持久关闭、批准合成 canary 假云路径正对照、画像/secret 同一合成标记在获批本地路径的正对照及受限云路径零 payload、并发重导拒绝、固定身份 session 参数注入拒绝、篡改 cache 正文出口拒绝、缺失独立锁拒绝，以及**真实两个 Python 子进程**在 barrier 后删除不同 doc：两个签名事件均保留、恢复旧备份后两份原文及全部衍生引用/cache 不复活。Windows 锁路径已执行测试；POSIX fallback 未在该机器实测。

首轮运行发现 Windows `WinError 32`：`sqlite3.Connection` 的上下文管理只 commit/rollback、不 close，首次 provision 留下连接导致合成台账无法移走以注入 missing 故障。已修复为显式 `finally: close()` 的 `sqlite_store`，生产初始化/备份及测试 fixture 统一使用，重跑全部用例。没有把这个失败隐藏成通过。

### 明确未测 / 不得外推

- Hindsight 原生 bank/API/recall/reflect/page 缺陷是否修复，真实插件/自动钩子、新 worker 会话加载。
- 真实普通 worker 身份/进程/OS 隔离，直接文件/端口绕过，同 OS 账号恶意操作。
- 真实 provider/TLS/出云请求、网络包、真实凭据与画像、历史云端资料删除。
- Host/Task Board 控制链、真实 worktree 路由、daemon 冷启动/下载/认证/端口冲突。
- 运行中进程强杀/掉电/硬件故障和分布式存储一致性。此处是 SQLite 故障注入与离线适配器测试。

因此这份证据只支持“新离线适配器的被测契约通过”，不支持 R02 的生产 API/文件防绕过已经完成；不支持 P4 或 P3 生产放行，也不重新启用任何功能。
