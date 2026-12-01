import asyncio
import hmac
import ipaddress
import os
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from aiohttp import web
from dotenv import set_key

from .config import safe_data_path
from .exporter import artifact_links, calendar_bytes
from .ingest import store_attachment
from .schemas import InboundEnvelope
from .timeparse import try_handle_quick_command

def create_app(inbox):
    cfg, db = inbox.cfg, inbox.db
    root, settings = cfg["data_dir"], cfg["web"]
    token = os.getenv(settings["token_env"],"").strip()
    calendar = os.getenv(settings.get("calendar_token_env","CALENDAR_TOKEN"),"").strip()
    host = settings["host"]
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host == "localhost"
    if not local and not token:
        raise ValueError("非环回工作台需要 WEB_TOKEN")
    zone = ZoneInfo(cfg["app"]["timezone"])
    providers = cfg["providers"]
    @web.middleware
    async def guard(req, handler):
        secret = (calendar if req.path=="/calendar.ics" else "") or token
        supplied = req.headers.get("Authorization","").removeprefix("Bearer ") or req.query.get("token","")
        if secret and not hmac.compare_digest(secret.encode(),supplied.encode()):
            raise web.HTTPUnauthorized()
        if local and req.url.host not in ("localhost","127.0.0.1","::1",host):
            raise web.HTTPForbidden()
        if req.method=="POST" and req.headers.get("Origin") and req.headers["Origin"] != str(req.url.origin()):
            raise web.HTTPForbidden()
        try:
            return await handler(req)
        except (ValueError,KeyError,TypeError):
            raise web.HTTPBadRequest(text="参数无效")
    app = web.Application(middlewares=[guard],client_max_size=50*1024**2)
    routes = web.RouteTableDef()
    @routes.get("/")
    async def index(req):
        return web.FileResponse(Path(__file__).with_name("assets")/"workbench.html",headers={"Referrer-Policy":"no-referrer"})
    @routes.get("/api/state")
    async def state(req):
        def rows(sql):
            return list(map(dict,db.rows(sql)))
        versions = rows("SELECT task_id,version,artifacts_json FROM task_revisions WHERE staging_dir IS NULL ORDER BY version")
        for v in versions:
            v["files"] = artifact_links(root,v.pop("artifacts_json"))
        return web.json_response(dict(tasks=rows("SELECT id,title,status FROM tasks ORDER BY id DESC"),versions=versions,
            todos=rows("SELECT id,title,status,due_at FROM todos ORDER BY due_at"),
            deliveries=rows("""SELECT dedupe_key,status,text_body FROM deliveries WHERE status IN ('unknown','failed')
                OR (chat_key IN ('web:local','cli:local') AND status='sent') ORDER BY updated_at DESC"""),
            keys={p:"已配置 ••••" if os.getenv(v["api_key_env"]) else "未配置" for p,v in providers.items()}))
    @routes.post("/api/ask")
    async def ask(req):
        fields, files = {}, []
        if req.content_type=="multipart/form-data":
            reader = await req.multipart()
            async with asyncio.timeout(45):
                async for part in reader:
                    if part.filename:
                        async def chunks():
                            while chunk := await part.read_chunk():
                                yield chunk
                        files.append(await store_attachment(root,part.filename,chunks(),datetime.now(zone)))
                    elif part.name in ("text","msg_id"):
                        fields[part.name] = await part.text()
        else:
            fields = await req.json()
        if not fields.get("text") and not files:
            raise web.HTTPBadRequest(text="请输入任务或选择附件")
        env = InboundEnvelope(channel="web",chat_key="web:local",sender_id="local",msg_id=fields.get("msg_id") or uuid4().hex,
            raw_text=fields.get("text",""),attachments=files,created_at=int(time.time()))
        result = await inbox.submit(env)
        return web.json_response({"result":getattr(result,"reply_text",result)})
    @routes.post("/api/todos/{id:\\d+}/action")
    async def action(req):
        row = db.one("SELECT chat_key FROM todos WHERE id=?", (req.match_info["id"],))
        if not row:
            raise web.HTTPNotFound()
        cmd = "#"+req.match_info["id"]+" "+(await req.json())["action"]
        reply = try_handle_quick_command(db,cfg,row[0],cmd,datetime.now(zone))
        return web.json_response({"result":reply.reply_text})
    @routes.post("/api/deliveries/{key}/retry")
    async def retry(req):
        if not db.requeue_unknown(req.match_info["key"],manual=True):
            raise web.HTTPConflict(text="该投递已失效或正在处理")
        return web.json_response({"result":"已加入补发队列"})
    @routes.post("/api/config/keys")
    async def keys(req):
        data = await req.json()
        provider = providers[data["provider"]]
        name = provider["api_key_env"]
        value = data.get("key") or os.getenv(name,"")
        if not value or not value.isascii() or any(c.isspace() or not c.isprintable() for c in value):
            raise ValueError()
        if data.get("test"):
            try:
                async with asyncio.timeout(10), httpx.AsyncClient(timeout=10) as client:
                    res = await client.get(provider["base_url"].rstrip("/")+"/models",headers={"Authorization":"Bearer "+value})
                    res.raise_for_status()
            except (TimeoutError,httpx.HTTPError):
                raise web.HTTPBadRequest(text="供应商连接或认证失败")
        if data.get("key"):
            set_key(str(cfg["home"]/".env"),name,value)
            os.environ[name] = value
        return web.json_response({"result":"已验证" if data.get("test") else "已保存"})
    @routes.get("/artifacts/{task:T[0-9]+}/{ver:v[0-9]+}/{name}")
    async def artifact(req):
        name = req.match_info["name"]
        if Path(name).name!=name or any(c in name for c in "/\\:"):
            raise web.HTTPNotFound()
        path = safe_data_path(root,"artifacts/{task}/{ver}/{name}".format_map(req.match_info))
        if not path.is_relative_to(root/"artifacts") or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path,headers={"Content-Disposition":"attachment","X-Content-Type-Options":"nosniff"})
    @routes.get("/calendar.ics")
    async def ics(req):
        return web.Response(body=calendar_bytes(db.rows("SELECT * FROM todos"),zone),content_type="text/calendar")
    app.add_routes(routes)
    return app
