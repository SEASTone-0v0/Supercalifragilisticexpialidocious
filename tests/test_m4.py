import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-m", "datongling"]
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@pytest.fixture
def sandbox(tmp_path):
    home = tmp_path / "中文 工作目录"
    home.mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    template = (ROOT / "config.example.toml").read_text("utf-8")
    (home / "config.toml").write_text(template.replace("18765", str(port)), "utf-8")
    return home, {**os.environ, "DATONGLING_HOME": str(home), "DATONGLING_DATA_DIR": "data",
                  "WEB_TOKEN": "", "PYTHONUTF8": "1"}, port


def cli(env, *args, timeout=12):
    return subprocess.run(CLI + list(args), env=env, creationflags=HIDDEN, capture_output=True,
                          cwd=env["DATONGLING_HOME"], text=True, encoding="utf-8", timeout=timeout)


def test_check(sandbox):
    home, env, _ = sandbox
    (home / ".env").write_text("KIMI_API_KEY=private_check_canary", "utf-8")
    start = time.monotonic()
    result = cli(env, "check", timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert time.monotonic() - start < 10 and not (home / "data").exists()
    assert "private_check_canary" not in result.stdout + result.stderr
    for item in ("WAL", "FTS5", "90", "docx", "xlsx", "pdf", "pptx", "html", "md", "ics", "kimi"):
        assert item in result.stdout


def test_engineering_limits():
    modules = sorted((ROOT / "datongling").glob("*.py"))
    assert 13 <= len(modules) <= 14
    assert sum(len(p.read_bytes().splitlines()) for p in modules) <= 3200
    assert len((ROOT / "README.md").read_bytes().splitlines()) <= 35
    assert not (ROOT / "data").exists() and not (ROOT / ".venv").exists()
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    for name in filter(None, names):
        data = (ROOT / name).read_bytes()
        if b"\0" not in data:
            assert not re.search(rb"(?<![a-zA-Z])[a-zA-Z]:[\\/](?!/)", data), name
            assert not re.search(rb"[/\\](?:Users|home)[/\\][\w\x80-\xff.-]+[/\\]", data, re.I), name

def powershell(command):
    return subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                    command], creationflags=HIDDEN, timeout=20)


def status_pid(env):
    result = cli(env, "bg", "status")
    return int(result.stdout.split()[-1]) if result.returncode == 0 else None


def test_exclusive_serve_and_crash_recovery(sandbox):
    import signal
    home, env, _ = sandbox
    child = subprocess.Popen(CLI + ["serve"], env=env, cwd=home, creationflags=HIDDEN)
    try:
        for _ in range(30):
            pid = status_pid(env)
            if pid:
                break
            assert child.poll() is None
            time.sleep(.1)
        assert pid
        start = time.monotonic()
        duplicate = cli(env, "serve", timeout=3)
        assert duplicate.returncode == 3 and "已有运行实例" in duplicate.stderr
        assert time.monotonic() - start < 3
        os.kill(pid, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
        child.wait(timeout=5)
        assert cli(env, "bg", "start").returncode == 0
        assert status_pid(env)
    finally:
        cli(env, "bg", "stop")
        child.wait(timeout=6)


def test_background(sandbox):
    home, env, port = sandbox
    try:
        result = cli(env, "bg")
        assert result.returncode == 0, result.stdout + result.stderr
        pid = status_pid(env)
        assert pid and cli(env, "bg", "start").returncode == 0 and status_pid(env) == pid
        local = build_opener(ProxyHandler({}))
        with local.open(f"http://127.0.0.1:{port}/api/state", timeout=2) as response:
            assert json.load(response)["tasks"] == []
        if os.name == "nt":
            metrics = powershell(f"Get-Process -Id {pid} | Select-Object WorkingSet64,ProcessName,"
                                 "@{n='Window';e={$_.MainWindowHandle.ToInt64()}} | ConvertTo-Json")
            info = json.loads(metrics)
            assert info["ProcessName"].lower() == "pythonw" and info["Window"] == 0
            rss = info["WorkingSet64"]
        else:
            rss = int(re.search(r"VmRSS:\s+(\d+)", Path(f"/proc/{pid}/status").read_text())[1]) * 1024
        print(f"idle RSS {rss / 2**20:.1f} MiB")
        assert rss <= 120_000_000
    finally:
        assert cli(env, "bg", "stop").returncode == 0
    assert status_pid(env) is None and not (home / "data/run.control").exists()
    if os.name == "nt":
        assert not powershell(f"(Get-Process -Id {pid} -ErrorAction SilentlyContinue).Id; exit 0").strip()
    else:
        stat = Path(f"/proc/{pid}/stat")
        assert not stat.exists() or stat.read_text().split()[2] == "Z"


@pytest.mark.skipif(os.name != "nt", reason="Windows Task Scheduler")
def test_cmd_dry_run(sandbox):
    home, env, _ = sandbox
    query = "Get-ScheduledTask | Where-Object TaskName -eq DatonglingAgent | ForEach-Object {Export-ScheduledTask -TaskName $_.TaskName -TaskPath $_.TaskPath}"
    before = powershell("$ErrorActionPreference='Stop'; " + query)
    for name in ("安装.cmd","卸载.cmd","hosting.ps1"):
        shutil.copy2(ROOT/name, home/name)
    (home/"config.toml").unlink()
    # cmd may disable implicit current-directory lookup. Add only this fixture directory.
    env["PATH"] = str(home) + os.pathsep + env["PATH"]
    for name in ("安装.cmd", "卸载.cmd"):
        result = subprocess.run(["cmd.exe", "/d", "/c", name, "--dry-run"], cwd=home, env=env,
                                creationflags=HIDDEN, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr
        plan = json.loads(result.stdout)
        assert Path(plan["WorkingDirectory"]) == home
        assert Path(plan["Execute"]) == Path(env["LOCALAPPDATA"])/"Datongling/venv/Scripts/pythonw.exe"
        assert plan["Name"] == "DatonglingAgent" and plan["Arguments"] == "-m datongling serve"
        assert plan["RestartInterval"] == "PT1M" and plan["MultipleInstances"] == "IgnoreNew"
    assert not any((home/name).exists() for name in ("config.toml",".env",".venv","data"))
    assert powershell("$ErrorActionPreference='Stop'; " + query) == before


@pytest.mark.asyncio
async def test_migrate_data_only(sandbox, monkeypatch):
    import httpx
    from datongling.config import load_config
    from datongling.db import Database
    from datongling.engine import Engine
    from datongling.llm import Router
    from test_m2 import completion, sheet

    home, env, port = sandbox
    monkeypatch.setenv("DATONGLING_DATA_DIR", "data")
    for key in ("DEEPSEEK_API_KEY", "KIMI_API_KEY"):
        monkeypatch.setenv(key,"offline")
    def model(request):
        prompt = json.loads(request.content)["messages"][1]["content"]
        if "返回完整新版蓝图" in prompt:
            prior = json.loads(prompt.split("上版资料：\n")[1].splitlines()[1])
            prior["tabs"][0]["rows"][0][1] += 10
            return completion({"blueprint": prior})
        if "已锁定父任务" in prompt:
            return completion({"intent":"followup","title":"Budget"})
        return completion(dict(intent="doc",title="Budget",deliverable={"blueprint":sheet(["xlsx","md"]).model_dump()},
                               todos=[dict(title="核对预算",raw_time_expr="明天下午三点")]))
    async def revise(cfg, instruction):
        db = Database(cfg["data_dir"]/"assistant.db")
        db.create_task("cli:local",instruction,"doc")
        await Engine(db,cfg,Router(db,cfg,httpx.MockTransport(model))).run_once()
        return db
    cfg = load_config(home)
    await revise(cfg, "生成预算")
    db = await revise(cfg, "T001 调整预算")
    records = db.rows("SELECT version,artifacts_json FROM task_revisions ORDER BY version")
    assert [r[0] for r in records] == [1,2]
    original = [f for row in records for f in json.loads(row[1])]
    assert len(original) == 4
    for item in original:
        assert hashlib.sha256((home/"data"/item["rel_path"]).read_bytes()).hexdigest() == item["sha256"]
    other = home.parent/"新环境 B"
    shutil.copytree(home/"data", other/"data")
    # Fresh deployment settings are independent of the source. Read migrated history via HTTP.
    template = (ROOT/"config.example.toml").read_text("utf-8").replace("18765",str(port))
    (other/"config.toml").write_text(template,"utf-8")
    new_env = {**env, "DATONGLING_HOME": str(other)}
    try:
        assert cli(new_env, "bg", "start").returncode == 0
        local = build_opener(ProxyHandler({}))
        with local.open(f"http://127.0.0.1:{port}/api/state", timeout=2) as response:
            state = json.load(response)
        assert [r["version"] for r in state["versions"]] == [1,2]
        assert state["todos"][0]["status"] == "open"
    finally:
        assert cli(new_env, "bg", "stop").returncode == 0
    cfg = load_config(other)
    db = await revise(cfg, "T001 调整预算")
    assert db.one("SELECT rowid FROM tasks_fts WHERE tasks_fts MATCH 'Budget'")[0] == 1
    assert db.one("SELECT title,status FROM todos")[:] == ("核对预算","open")
    spec, products = db.one("SELECT structured_spec, artifacts_json FROM task_revisions WHERE version=3")
    assert json.loads(spec)["tabs"][0]["rows"][0][1] == 1020
    for item in original + json.loads(products):
        assert hashlib.sha256((other/"data"/item["rel_path"]).read_bytes()).hexdigest() == item["sha256"]
    assert not (home/"data/artifacts/T001/v3").exists()


def test_invalid_configuration_is_redacted(sandbox):
    home, env, _ = sandbox
    (home/".env").write_text("bad syntax = private_canary", "utf-8")
    result = cli(env,"check")
    assert result.returncode == 1 and "失败" in result.stdout
    assert "private_canary" not in result.stdout + result.stderr
    assert not (home/"data").exists()


def test_concurrent_sqlite_sidecars(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from datongling.db import Database

    db = Database(tmp_path/"assistant.db")
    def read_and_write(worker):
        for i in range(35):
            db.create_task("local", f"任务 {worker}-{i}", "qa")
            assert db.one("SELECT count(*) FROM tasks")[0] >= 1
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read_and_write, range(4)))
    assert db.one("SELECT count(*) FROM tasks")[0] == 140
