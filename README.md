# 大统领 Datongling

本地优先的个人办公与提醒小助手：甩进聊天记录或文件，产出 Word / Excel / PDF / PPT，保留每一版历史，按点提醒待办。

**第一次使用？** 3 分钟保姆级指南见 [上手教程.md](./上手教程.md)。

1. **Windows 30 秒开跑**：双击 `安装.cmd`。自动配好环境、离线体检并静默常驻后台，装完自动打开工作台（开机自启；预览计划可用 `安装.cmd --dry-run`）。首次安装需联网，未装 `uv` 时需 WinGet。
2. **双模接活，零 Key 也能跑**：默认先尝试已配 Key 的 API 供应商，再自动接力本机已登录的 Codex、Antigravity（`agy`）、Claude Code、Gemini CLI 或 OpenCode（本机读图走 Codex）。
   工作台右侧「模型大脑」可一眼查看各通道状态、保存 Key 并点击「测试连接」。「已就绪」说明已找到程序，测试通过才表示登录和模型可用。
   可在 `config.toml` 的 `[routes]` 调整「供应商/模型」顺序（`default` 沿用 CLI 默认模型），`[providers.<名称>]` 支持用 `executable_env` 指定自定义路径，`[timeouts].cli_seconds` 默认 90 秒。
   本地模型可把 `ollama/已安装模型名` 加进路由，LM Studio 可设 `base_url = "http://127.0.0.1:1234/v1"`，本机地址免填 Key。
3. **打开工作台或命令行派活**：访问 <http://127.0.0.1:18765> 打字、选灵感气泡或拖入多附件，按 `Ctrl+Enter` 发送。也支持 PowerShell 单次调用：

```powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path $env:LOCALAPPDATA 'Datongling\venv'
uv run --frozen datongling ask "整理合同要点并周五提醒我" -f 合同.pdf
```

**后台管理与体检**：在上述 PowerShell 运行 `uv run --frozen datongling bg status`（换成 `stop` / `start` 启停）；运行 `uv run --frozen datongling check` 离线体检；日志位于 `./data/logs/app.log`。双击 `卸载.cmd` 停服务并移除自启，数据与环境完整保留。

**企微与 QQ 派活**：企微在 `config.toml` 开启 `wecom.enabled`、填 `whitelist.wecom_users`，并在 `.env` 填 `WECOM_BOT_ID` / `WECOM_BOT_SECRET`。QQ 开启 `onebot.enabled`、填 NapCat 正向 WebSocket 地址与 `whitelist.qq_users` / `qq_groups`，`.env` 填 `ONEBOT_ACCESS_TOKEN`（群内 `@机器人` 或 `/dt`）。

**模板套用、改稿与周期**：上传空白表格或合同模板并附上材料即可按原样式填空；带上原任务号（如 `T001`）跨天改稿自动留存 `v1 → v2`。支持自然语言设每周/每月周期提醒，完成自动顺延、取消即终止。

**离线看板与手机预览**：双击 `./data/看板.html` 断网也能看全局；工作台「打开全局看板 ↗」提供 7 天有效只读链接。渠道发文件受限时，可配 `[web].public_base_url` 自动推送手机预览链接。

**自动备份与迁移**：每日晚报自动热备数据库（保留 7 份），也可手动跑 `datongling backup`。整套迁往 Linux 时，先停旧服务再完整复制 `./data/`，在同版本项目配好 `.env` 和 `config.toml` 后运行 `uv sync --frozen && uv run --frozen datongling serve`。

**Docker 部署**：在 Linux 配置 `web.host = "0.0.0.0"` 与 `WEB_TOKEN` 后运行：

```sh
docker build -t datongling .
docker run -d --name datongling --restart unless-stopped -p 127.0.0.1:18765:18765 \
  --env-file .env -v "$PWD/config.toml:/app/config.toml:ro" -v "$PWD/data:/app/data" datongling
```
