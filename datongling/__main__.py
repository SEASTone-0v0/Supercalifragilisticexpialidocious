import argparse
import asyncio
import logging
import socket
import time
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

def serve(inbox):
    from aiohttp import web
    from .adapters import OneBot, WeCom
    from .engine import Engine
    from .exporter import ProjectionDebouncer
    from .scheduler import Scheduler
    from .web_local import create_app
    cfg, db = inbox.cfg, inbox.db
    app = create_app(inbox)
    async def workers(app):
        engine = Engine(db,cfg)
        adapters = {name:cls(inbox) for name,section,cls in (("qq","onebot",OneBot),("wecom","wecom",WeCom)) if cfg[section]["enabled"]}
        sched, views = Scheduler(db,cfg,adapters), ProjectionDebouncer(db,cfg)
        async def work():
            while True:
                try:
                    if await engine.run_once():
                        continue
                except Exception:
                    logging.getLogger("datongling").exception("任务执行失败")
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
    app.cleanup_ctx.append(workers)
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
    group = inbox.groups[("cli","cli:local")]
    group.timer.cancel()
    inbox._flush(("cli","cli:local"),group)
    await Engine(inbox.db,inbox.cfg).run_once(result)
    row = inbox.db.one("""SELECT text_body,files_json FROM deliveries WHERE task_id=(
        SELECT task_id FROM messages WHERE channel='cli' AND msg_id=?) ORDER BY rowid DESC LIMIT 1""",(env.msg_id,))
    if row:
        import json
        print(row[0],*(str(inbox.cfg["data_dir"]/a["rel_path"]) for a in json.loads(row[1])),sep="\n")

def main():
    parser = argparse.ArgumentParser(prog="datongling",description="大统领本地工作台")
    parser.add_argument("--version",action="version",version=f"%(prog)s {version('datongling')}")
    cmds = parser.add_subparsers(dest="cmd",required=True)
    task = cmds.add_parser("ask")
    task.add_argument("text")
    task.add_argument("-f",dest="files",type=Path,action="extend",nargs="+",default=[])
    cmds.add_parser("todo").add_argument("command",nargs="*")
    for name in ("serve","check","bg","rebuild"):
        cmds.add_parser(name)
    args = parser.parse_args()
    if args.cmd in ("check","bg"):
        parser.exit(2,"此入口由 M4 完善。\n")
    from .config import load_config
    from .db import Database
    from .exporter import refresh_views
    from .ingest import Inbox
    cfg = load_config()
    inbox = Inbox(Database(cfg["data_dir"]/"assistant.db"),cfg)
    if args.cmd=="serve":
        serve(inbox)
    elif args.cmd=="rebuild":
        refresh_views(inbox.db,cfg)
    elif args.cmd=="todo":
        from .timeparse import try_handle_quick_command
        from zoneinfo import ZoneInfo
        result = try_handle_quick_command(inbox.db,cfg,"cli:local"," ".join(args.command) or "待办",datetime.now(ZoneInfo(cfg["app"]["timezone"])))
        print(result.reply_text if result.handled else "无法识别的待办口令")
        if result.changed:
            refresh_views(inbox.db,cfg)
        return int(not result.handled)
    else:
        asyncio.run(ask(inbox,args))

if __name__=="__main__":
    raise SystemExit(main())
