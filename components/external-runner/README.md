# 外部 CLI 执行器（Experimental / Windows-only）

> 状态：**实验**。Windows-only；外部 Kimi / CodeBuddy CLI 与 `zstandard` 需自备；
> `cwd + diff` 不是 OS 沙箱；不含凭据与二进制。

## 文件

- `runner.py`：Kimi / CodeBuddy 双后端执行器。实际使用 `Path(__file__).resolve().parent`
  相对定位（非绝对硬编码）。
- `read_session.py`：敏感正文导出工具，**只接收命令行路径**，不含任何真实会话 ID。

## 运行

```bash
python runner.py --help
python read_session.py --help
```

## 安全注意

- 需自备外部 CLI 与 `zstandard` 依赖；本包不附带二进制/第三方 CLI/venv。
- 运行会执行外部命令，注意隔离与逐次授权。
- 未收入 `kimi-install.ps1` / `read_session2.py` / hindsight 启动脚本或任何 runs/CLI/home/venv 状态。
