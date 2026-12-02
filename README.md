# 大统领 · DSH 核心五件套

身份与接班 · Task Board S00–S12 · 三档模型路由 · 四项个人护栏 · 分层记忆

Python ≥ 3.12 · Windows PowerShell

## 3 步接入本机 DSH

```powershell
$plugins = Read-Host "DSH 插件目录"
python -B tools/install_local.py init
python -B tools/install_local.py sync --dsh-plugins-dir $plugins --mode junction
python -B tools/install_local.py verify --dsh-plugins-dir $plugins
```

单一配置：`DSH_CHIEF_HOME/config.json`（默认 `~/.dsh-chief/`）。

| 批次 | 核心交付内容 |
| --- | --- |
| PR1 | 单一配置契约、3 步挂载工具与零明文校验器 |
| PR2 | 根会话冷启动与自学习原语 |
| PR3（待衔接） | 单入口 3 档模型路由 |
| PR4（待衔接） | 四护栏与 Hindsight 门禁 |
| PR5（待衔接） | 看板软门禁与晨检收口 |

[S00–S12](docs/SOP-S00-S12.md) · [底座实证接口与覆盖边界](docs/BOUNDARIES.md)

## 管家习惯表与短技能索引

```powershell
$learn = "runtime-components/执行器/chief_learn.py"
python -B $learn habit upsert --category 交付 --trigger 验收 --rule 附验收回执
python -B $learn habit upsert --category 交付 --trigger 独立验收 --replace 验收 --rule 附验收回执
python -B $learn habit upsert --category 交付 --trigger 独立验收 --delete
```

`playbook register <file>`：仅在父卡达 S11 `done` 且用户确认后调用。
使用 `DSH_CHIEF_HOME/playbook.md` 模板，填写五节与验证日期。退出码 `3` 表示先合并现有条目。
