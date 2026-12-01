# 大统领 Datongling

**第一次使用？** 见 [上手教程.md](./上手教程.md)。

1. Windows 双击 `安装.cmd`。安装器用当前账户准备环境、离线体检并启动工作台，安装完成自动打开工作台，以后登录自动运行。预览用 `安装.cmd --dry-run`。首次安装需要联网，未安装 uv 时需要 WinGet。
2. API Key 与本机 Agent 双模即用。默认先试已配 Key 的 HTTP 供应商，再调用本机已安装并登录的 Codex、agy、Claude Code、Gemini CLI 或 OpenCode。零 Key 可直接派活，本机识图走 Codex。
   工作台可查看通道状态、保存 Key 和测试连接。「已就绪」表示发现可执行文件，测试成功才表示登录与模型可用。
   在 `config.toml` 的 `[routes]` 调整「供应商/模型」，`default` 沿用 CLI 默认模型。`[providers.<名称>]` 可设 `executable_env` 指向存放程序路径的环境变量。`[timeouts].cli_seconds` 默认 90 秒。
   本地 HTTP 可把 `ollama/已安装模型名` 加入路由，LM Studio 可设 `base_url = "http://127.0.0.1:1234/v1"`。环回端口支持免 Key。已有自定义配置可从 `config.example.toml` 复制所需通道和路由。
3. 打开 <http://127.0.0.1:18765> 派活或分批拖入文件，按 Ctrl+Enter 发送。PowerShell 也可单次运行：

```powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path $env:LOCALAPPDATA 'Datongling\venv'
uv run --frozen datongling ask "整理合同要点并周五提醒我" -f 合同.pdf
```

**后台与排障**　在上述 PowerShell 中运行 `uv run --frozen datongling bg status`；将 `status` 换成 `stop` 或 `start` 可停止或启动。运行 `uv run --frozen datongling check` 可离线体检，服务日志在 `data/logs/app.log`。双击 `卸载.cmd` 停止服务并移除登录任务，保留数据和环境。

**QQ**　在 `config.toml` 启用 `onebot.enabled`，填写 NapCat 正向 WebSocket 地址和 QQ 用户、群白名单，在 `.env` 填 `ONEBOT_ACCESS_TOKEN`。群内 @机器人或使用 `/dt`。

**企微**　启用 `wecom.enabled`，填写 `whitelist.wecom_users`，在 `.env` 填 `WECOM_BOT_ID` 与 `WECOM_BOT_SECRET`。

**模板与周期**　上传公司表单或合同，说明“套用模板”并附填写材料。后续可指定原任务编号改稿。支持每周一、三等周期提醒，完成后自动顺延，取消后终止。

**手机查看**　工作台的「打开看板」提供七天有效的只读链接。渠道附件受限时，可用 `[web].public_base_url` 指定手机可达的服务地址以接收预览链接。

**备份与迁移**　晚报时自动在线备份数据库，也可运行 `datongling backup`，保留最近七份。完整迁移时先停止服务并等单次 CLI 任务结束，再完整复制 `data/`。在 Linux 同版本项目中放回该目录，另行配置 `.env` 和 `config.toml`，运行 `uv sync --frozen && uv run --frozen datongling serve`。历史成品、索引与未完待办随数据目录恢复。

**Docker**　在 Linux 项目目录设置 `web.host = "0.0.0.0"` 并配置 `WEB_TOKEN` 后运行：

```sh
docker build -t datongling .
docker run -d --name datongling --restart unless-stopped -p 127.0.0.1:18765:18765 \
  --env-file .env -v "$PWD/config.toml:/app/config.toml:ro" -v "$PWD/data:/app/data" datongling
```
