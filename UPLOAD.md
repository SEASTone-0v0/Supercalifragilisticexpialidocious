# 上传到 GitHub（UPLOAD）

> 本文件只给**两种上传方式**，不代用户执行 `git init` / `git push` / `gh` 上传。
> 上传前必须先通过 `python tools/verify_release.py`。

## 前置检查

```bash
# 在 datongling/ 目录（仓库根）运行
python tools/verify_release.py
# 应输出 manifest.sha256 且无阻断项；如有阻断，先处理再继续
```

## 方式一：GitHub 网页上传

1. 打开 https://github.com/new 创建空仓库（**不要**勾选 README/.gitignore/license，避免冲突）。
2. 点「uploading an existing file」或「Add file → Upload files」。
3. 把 `datongling/` 下**全部**文件/目录拖入（保留目录结构）。
4. 填写 commit 信息后提交。

## 方式二：命令行

```bash
cd datongling
git init
git add .
git commit -m "release: datongling public capability package"
git branch -M main
git remote add origin <你的仓库 URL>
git push -u origin main
```

## 上传前红线自查

- 确认无 `.env` / `.git` / `node_modules` / `__pycache__` / `*.sqlite` / `*.jsonl` / `*.zstd`。
- 确认 `manifest.sha256` 已生成且与当前文件一致。
- 确认没有真实画像/凭据/日志/会话/台账；`templates/` 内为占位符模板。
