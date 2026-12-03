import re, argparse, asyncio, logging, os, sys
import json, socket, subprocess, time, tomllib
from datetime import datetime, time as clock_time
from importlib.metadata import requires, version
from pathlib import Path
from uuid import uuid4

from .config import safe_data_path, load_config, acquire_instance_lock, CLIS, provider_status, is_loopback_host
from urllib.parse import urlsplit
from .db import Database

def serve(inbox):
    from aiohttp import web
    from .engine import Engine
    from .exporter import ProjectionDebouncer, atomic_write
    from .scheduler import Scheduler, guarded_loop
    from .web_local import create_app
    cfg, db = inbox.cfg, inbox.db
    app = create_app(inbox)
    async def workers(app):
        engine = Engine(db,cfg)
        adapters = {}
        if cfg["onebot"]["enabled"] or cfg["wecom"]["enabled"]:
            from .adapters import OneBot, WeCom
            adapters = {name: cls(inbox) for name, section, cls in (("qq","onebot",OneBot),("wecom","wecom",WeCom))
                        if cfg[section]["enabled"]}
        sched, views = Scheduler(db,cfg,adapters), ProjectionDebouncer(db,cfg)
        @guarded_loop
        async def work():
            if not await engine.run_once():
                await asyncio.sleep(1)
        db.recover_deliveries()
        await views.flush()
        async with asyncio.TaskGroup() as group:
            jobs = [group.create_task(fn()) for fn in [sched.run,sched.outbox,work,*(a.run for a in adapters.values())]]
            try:
                yield
            finally:
                for job in jobs:
                    job.cancel()
        await views.flush()
    async def control(app):
        path = safe_data_path(cfg["data_dir"], "run.control")
        key = uuid4().hex
        prefix = f"{key} {cfg['data_dir'].as_uri()}"
        async def handle(reader, writer):
            try:
                line = await asyncio.wait_for(reader.readline(), 1)
                if line in (f"{prefix} stop\n".encode(), f"{prefix} status\n".encode()):
                    writer.write(f"{os.getpid()}\n".encode())
                    await writer.drain()
                    if line.endswith(b" stop\n"):
                        asyncio.get_running_loop().call_soon(shutdown)
            except (ValueError, OSError):
                pass
            finally:
                writer.close()
        def shutdown():
            raise web.GracefulExit()
        async with await asyncio.start_server(handle, "127.0.0.1", 0, limit=8192) as server:
            atomic_write(path, f"{server.sockets[0].getsockname()[1]} {key}".encode())
            try:
                yield
            finally:
                path.unlink(missing_ok=True)
    app.cleanup_ctx.extend((workers, control))
    host = cfg["web"]["host"]
    with socket.create_server((host,cfg["web"]["port"]),family=socket.AF_INET6 if ":" in host else socket.AF_INET) as sock:
        web.run_app(app,sock=sock,access_log=None,print=None)

async def ask(inbox, args):
    from .engine import Engine
    from .ingest import store_attachment, file_chunks
    from .schemas import InboundEnvelope
    env = InboundEnvelope(channel="cli",chat_key="cli:local",sender_id="local",msg_id=uuid4().hex,
                          raw_text=args.text,created_at=int(time.time()))
    for path in args.files:
        env.attachments.append(await store_attachment(inbox.cfg["data_dir"],path.name,file_chunks(path),datetime.now()))
    result = await inbox.submit(env)
    if hasattr(result,"reply_text"):
        print(result.reply_text)
        return
    key = ("cli","cli:local")
    inbox._flush(key,inbox.groups[key])
    await Engine(inbox.db,inbox.cfg).run_once(result)
    row = inbox.db.one("""SELECT d.text_body,d.files_json,t.status FROM messages m
        JOIN tasks t ON t.id=m.task_id LEFT JOIN deliveries d ON d.task_id=t.id
        WHERE m.channel='cli' AND m.msg_id=? ORDER BY d.rowid DESC LIMIT 1""",(env.msg_id,))
    if row and row[0] is not None:
        print(row[0],*(str(inbox.cfg["data_dir"]/a["rel_path"]) for a in json.loads(row[1])),sep="\n")
    return int(row is not None and row["status"] == "failed")

def background(cfg, action):
    root = cfg["data_dir"]
    endpoint = safe_data_path(root, "run.control")
    def request(command):
        try:
            port, key = endpoint.read_text("ascii").split()
            with socket.create_connection(("127.0.0.1", int(port)), timeout=.5) as conn:
                conn.sendall(f"{key} {root.as_uri()} {command}\n".encode())
                with conn.makefile("rb") as reply:
                    return int(reply.readline(32))
        except (OSError, ValueError, OverflowError):
            return False
    running = request("status")
    if action == "status" or action == "start" and running:
        print(f"运行中 PID {running}" if running else "未运行")
        return int(not running)
    if action == "stop":
        if not (root/"run.lock").exists():
            return 0
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with acquire_instance_lock(root):
                    print("已停止")
                    return 0
            except BlockingIOError:
                request("stop")
                time.sleep(.1)
        return 1
    python = Path(sys.executable)
    if os.name == "nt" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    child = subprocess.Popen([python, "-m", "datongling", "serve"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x08000008 if os.name == "nt" else 0, start_new_session=os.name != "nt")
    for _ in range(100):
        if request("status"):
            print("已启动")
            return 0
        if child.poll() not in (None, 3):
            break
        time.sleep(.1)
    print("启动失败，请查看数据目录的 logs/app.log")
    return 1

def check():
    from tempfile import TemporaryDirectory
    def verify(condition, label):
        if not condition:
            raise ValueError(label)
        print("通过", label)
    with TemporaryDirectory() as folder:
        root = Path(folder)
        try:
            section = "配置文件"
            cfg = load_config(data_dir=root, initialize=False)
            from dotenv.parser import parse_stream
            env_file = cfg["home"]/".env"
            if env_file.exists():
                with env_file.open(encoding="utf-8-sig") as stream:
                    verify(all(not item.error for item in parse_stream(stream)), ".env 语法")
            for name in ("artifacts", "journals"):
                (root/name).mkdir()
            deps = [re.match(r"[\w.-]+", dep)[0] for dep in requires("datongling")]
            verify(sys.version_info[:2] == (3,12), f"Python {sys.version.split()[0]}")
            print("依赖", " ".join(f"{d}={version(d)}" for d in deps))
            section = "数据库与租约"
            db = Database(root/"assistant.db")
            ident = db.create_task("check", "probe", "qa")
            verify(db.one("PRAGMA journal_mode")[0] == "wal" and
                   db.one("SELECT rowid FROM tasks_fts WHERE tasks_fts MATCH 'probe'")[0] == ident and
                   db.claim_task(10)["lease_until"] == 100 and db.claim_task(99) is None and db.claim_task(100),
                   "SQLite WAL / FTS5 / 90s 租约")
            section = "字体与渲染器"
            from .renderers import FONT, stage
            from .schemas import SheetIR
            ir = SheetIR(title="体检", formats=["docx","xlsx","pdf","pptx","md","html"],
                         tabs=[dict(name="自检",columns=[dict(name="项目")],rows=[["中文"]])])
            with stage({**cfg,"render":{"font_path":FONT}},ir,ident,1,datetime.now().date()) as (files,publish):
                publish()
            verify(all((root/f["rel_path"]).is_file() for f in files) and FONT.is_file(),
                   "随包中文字体 / " + " ".join(ir.formats))
            from .exporter import refresh_views
            refresh_views(db,cfg)
            verify(any((root/"journals").glob("*.md")) and all((root/p).stat().st_size for p in
                   ("看板.html","board-data.js","calendar.ics")), "日记 / 看板 / calendar.ics")
            section = "配置项"
            from .web_local import create_app
            from types import SimpleNamespace
            create_app(SimpleNamespace(cfg=cfg, db=db))
            providers = cfg["providers"]
            for field in ("morning","evening"):
                clock_time.fromisoformat(cfg["briefing"][field])
            routes = ("fast_extract","multimodal_long","doc_writer","heavy_ace")
            verify(all(isinstance(cfg["whitelist"][k], list) for k in ("qq_users","qq_groups","wecom_users"))
                   and all(cfg["timeouts"][k] > 0 for k in ("request_seconds","transfer_seconds"))
                   and all(cfg["budget"][k] >= 0 for k in ("gpt_daily_max_calls","gpt_daily_max_tokens"))
                   and all(isinstance(cfg[k]["enabled"], bool) for k in ("onebot","wecom"))
                   and cfg["timeouts"].get("cli_seconds", 90) > 0
                   and all(p["cli"] in CLIS if "cli" in p else
                           p["base_url"].startswith(("https://","http://")) and
                           (re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", p.get("api_key_env","")) or
                            is_loopback_host(urlsplit(p["base_url"]).hostname)) for p in providers.values()),
                   "凭据变量名 / 提醒 / 白名单 / 预算")
            verify(0 < cfg["web"]["port"] <= 65535 and all(chain and all(
                item.partition("/")[0] in providers and item.partition("/")[2] for item in chain)
                for chain in (cfg["routes"][k] for k in routes)), "config.toml / .env")
            for name, provider in providers.items():
                print("本机 Agent" if "cli" in provider else "HTTP", name, provider_status(provider))
        except Exception as exc:
            print("失败", section, type(exc).__name__)
            return 1
    return 0

def main():
    parser = argparse.ArgumentParser(prog="datongling",description="大统领本地工作台")
    parser.add_argument("--version",action="version",version=f"%(prog)s {version('datongling')}")
    cmds = parser.add_subparsers(dest="cmd",required=True)
    task = cmds.add_parser("ask")
    task.add_argument("text")
    task.add_argument("-f",dest="files",type=Path,action="extend",nargs="+",default=[])
    cmds.add_parser("todo").add_argument("command",nargs="*")
    for name in ("serve","check","rebuild","backup"):
        cmds.add_parser(name)
    cmds.add_parser("bg").add_argument("action", choices=("start","status","stop"), nargs="?", default="start")
    args = parser.parse_args()
    if args.cmd == "check":
        return check()
    try:
        cfg = load_config(initialize=args.cmd != "bg")
    except tomllib.TOMLDecodeError:
        print("配置错误：请检查 config.toml 的 TOML 语法",file=sys.stderr)
        return 1
    if args.cmd == "bg":
        return background(cfg, args.action)
    def open_inbox():
        from .ingest import Inbox
        return Inbox(Database(cfg["data_dir"]/"assistant.db"),cfg)
    if args.cmd == "serve":
        try:
            lock = acquire_instance_lock(cfg["data_dir"])
        except BlockingIOError as exc:
            logging.getLogger("datongling").error(str(exc))
            print(str(exc), file=sys.stderr)
            return 3
        try:
            with lock:
                serve(open_inbox())
        except Exception:
            logging.getLogger("datongling").exception("服务启动或运行失败")
            raise
        return 0
    from .exporter import refresh_views
    inbox = open_inbox()
    if args.cmd=="backup":
        from zoneinfo import ZoneInfo
        inbox.db.daily_maintenance(datetime.now(ZoneInfo(cfg["app"]["timezone"])),force=True)
    elif args.cmd=="rebuild":
        refresh_views(inbox.db,cfg,rebuild=True)
    elif args.cmd=="todo":
        from .timeparse import try_handle_quick_command
        from zoneinfo import ZoneInfo
        result = try_handle_quick_command(inbox.db,cfg,"cli:local"," ".join(args.command) or "待办",datetime.now(ZoneInfo(cfg["app"]["timezone"])))
        print(result.reply_text if result.handled else "无法识别的待办口令")
        if result.changed:
            refresh_views(inbox.db,cfg)
        return int(not result.handled)
    else:
        return asyncio.run(ask(inbox,args))

if __name__=="__main__":
    raise SystemExit(main())
