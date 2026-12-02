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
