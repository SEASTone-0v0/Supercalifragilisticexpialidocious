import asyncio, html, hmac, json, os, time
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import unquote
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from aiohttp import web
from dotenv import set_key
from pydantic import BaseModel

from .db import SQL
from .config import ASSETS, signed_path, preview_signature, safe_data_path, is_loopback_host, provider_access, provider_status
from .llm import Router, http_client
from .exporter import BOARD_PREFIX, artifact_links, board_script, calendar_bytes, overdue_at
from .ingest import store_attachment
from .schemas import InboundEnvelope
from .timeparse import try_handle_quick_command

class ConnectionProbe(BaseModel):
    ok: Literal[True]

async def json_object(req):
    data = await req.json()
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="请求体必须是 JSON 对象")
    return data

def create_app(inbox):
    cfg, db = inbox.cfg, inbox.db
    root, settings = cfg["data_dir"], cfg["web"]
    token = os.getenv(settings["token_env"],"").strip()
    calendar = os.getenv(settings.get("calendar_token_env","CALENDAR_TOKEN"),"").strip()
    local = is_loopback_host(host := settings["host"])
    if not local and not token:
        raise ValueError("非环回工作台需要 WEB_TOKEN")
    zone = ZoneInfo(cfg["app"]["timezone"])
    providers = cfg["providers"]
    def has_token(req, secret):
        supplied = req.headers.get("Authorization","").removeprefix("Bearer ") or req.query.get("token","")
        return not secret or hmac.compare_digest(secret.encode(),supplied.encode())

    @web.middleware
    async def guard(req, handler):
        secret = (calendar if req.path=="/calendar.ics" else "") or token
        board = req.path in ("/board","/board-data.js")
        preview = req.path.startswith("/preview/")
        if preview or board and ("sig" in req.query or "exp" in req.query):
            expiry = req.query.get("exp","")
            if not (expiry.isascii() and expiry.isdigit() and len(expiry)<=12 and int(expiry)>time.time()
                    and hmac.compare_digest(preview_signature(root,req.path,expiry).encode(),req.query.get("sig","").encode())):
                raise web.HTTPForbidden()
        elif not (local and board) and not has_token(req,secret):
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
        return web.FileResponse(ASSETS/"workbench.html",headers={"Referrer-Policy":"no-referrer"})
    @routes.get("/api/state")
    async def state(req):
        def rows(sql):
            return list(map(dict,db.rows(sql)))
        versions = rows("SELECT task_id,version,artifacts_json FROM task_revisions WHERE staging_dir IS NULL ORDER BY version")
        for v in versions:
            v["files"] = artifact_links(root,v.pop("artifacts_json"))
        todos = rows("SELECT id,title,status,due_at,all_day,rrule,seq FROM todos ORDER BY due_at")
        for todo in todos:
            todo["overdue_at"] = overdue_at(todo,zone)
        return web.json_response(dict(board=signed_path(cfg,"/board"),tasks=rows("SELECT id,title,status FROM tasks ORDER BY id DESC"),versions=versions,
            todos=todos,
            deliveries=rows(SQL["workbench_deliveries"]),
            keys={p:provider_status(v) for p,v in providers.items() if "cli" not in v},
            agents={p:provider_status(v) for p,v in providers.items() if "cli" in v},
            editable=[p for p,v in providers.items() if "api_key_env" in v and "cli" not in v]))
    @routes.view("/api/preferences")
    async def preferences(req):
        from .exporter import atomic_write
        path = safe_data_path(root,"偏好.md")
        if req.method=="GET":
            return web.json_response({"text":path.read_text("utf8")})
        if req.method!="POST":
            raise web.HTTPMethodNotAllowed(req.method,["GET","POST"])
        value = (await json_object(req))["text"]
        if not isinstance(value,str) or len(value)>64000:
            raise web.HTTPBadRequest()
        atomic_write(path,value)
        return web.json_response({"result":"偏好已保存"})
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
            fields = await json_object(req)
        if not fields.get("text") and not files:
            raise web.HTTPBadRequest(text="请输入任务或选择附件")
        env = InboundEnvelope(channel="web",chat_key="web:local",sender_id="local",msg_id=fields.get("msg_id") or uuid4().hex,
            raw_text=fields.get("text",""),attachments=files,created_at=int(time.time()))
        result = await inbox.submit(env)
        return web.json_response({"result":getattr(result,"reply_text",result)})
    @routes.post("/api/todos/{id:\\d+}/action")
    async def action(req):
        action = await json_object(req)
        with db.batch() as tx:
            row = tx.one("SELECT chat_key,seq FROM todos WHERE id=?", (req.match_info["id"],))
            if not row:
                raise web.HTTPNotFound()
            if action.get("seq",row["seq"]) != row["seq"]:
                raise web.HTTPConflict(text="待办已更新，请刷新后再操作")
            cmd = "#"+req.match_info["id"]+" "+action["action"]
            reply = try_handle_quick_command(tx,cfg,row[0],cmd,datetime.now(zone))
        return web.json_response({"result":reply.reply_text})
    @routes.post("/api/deliveries/{key}/retry")
    async def retry(req):
        if not db.requeue_unknown(req.match_info["key"],manual=True):
            raise web.HTTPConflict(text="该投递已失效或正在处理")
        return web.json_response({"result":"已加入补发队列"})
    @routes.post("/api/deliveries/{key}/dismiss")
    async def dismiss(req):
        if not db.one(SQL["dismiss_delivery"],(int(time.time()),req.match_info["key"]),write=True):
            raise web.HTTPConflict(text="该投递已处理")
        return web.json_response({"result":"已忽略"})
    @routes.post("/api/config/keys")
    async def keys(req):
        data = await json_object(req)
        ident = data["provider"]
        provider = providers[ident]
        if "cli" in provider:
            if not data.get("test") or data.get("key") or not provider_access(provider):
                raise web.HTTPBadRequest(text="请选择已就绪的 Agent 测试")
            route = next((r for chain in cfg["routes"].values() for r in chain if r.split("/",1)[0] == ident),
                         ident + "/default")
            start = time.monotonic()
            try:
                reply = await Router(db, {**cfg, "routes":{"probe":[route]}}).call("probe", '返回 {"ok":true}', ConnectionProbe)
            except RuntimeError:
                raise web.HTTPBadRequest(text="Agent 测试失败，请核对登录状态和模型名")
            return web.json_response({"result":f"{ident} · {reply.model} · {time.monotonic()-start:.2f} 秒"})
        name = provider.get("api_key_env")
        if not name and (data.get("key") or not data.get("test")):
            raise ValueError()
        value = data.get("key") or provider_access(provider)
        if not value or not value.isascii() or any(c.isspace() or not c.isprintable() for c in value):
            raise ValueError()
        if data.get("test"):
            try:
                async with asyncio.timeout(10), http_client(provider["base_url"], 10) as client:
                    res = await client.get(provider["base_url"].rstrip("/")+"/models",headers={} if value == "local" else {"Authorization":"Bearer "+value})
                    res.raise_for_status()
            except (TimeoutError,httpx.HTTPError):
                raise web.HTTPBadRequest(text="供应商连接或认证失败")
        if data.get("key"):
            set_key(str(cfg["home"]/".env"),name,value)
            os.environ[name] = value
        return web.json_response({"result":"已验证" if data.get("test") else "已保存"})
    @routes.get("/board")
    async def board(req):
        page = (ASSETS/"看板.html").read_text("utf8")
        if "sig" in req.query or has_token(req,token):
            expiry = int(req.query["exp"]) if "exp" in req.query else None
            url = signed_path(cfg,"/board-data.js",expiry)
            page = page.replace("./board-data.js",html.escape(url,quote=True))
        return web.Response(text=page,content_type="text/html",headers={"Referrer-Policy":"no-referrer","Cache-Control":"no-store"})
    @routes.get("/board-data.js")
    async def board_data(req):
        path = safe_data_path(root,"board-data.js")
        headers = {"Cross-Origin-Resource-Policy":"same-origin","Cache-Control":"no-store"}
        if "sig" not in req.query and not has_token(req,token):
            return web.FileResponse(path,headers=headers)
        expiry = int(req.query["exp"]) if "exp" in req.query else None
        def sign_snapshot():
            try:
                script = path.read_text("utf8")
            except FileNotFoundError:
                raise web.HTTPNotFound()
            board = json.loads(script.removeprefix(BOARD_PREFIX).rstrip().removesuffix(";"))
            for task in board["tasks"]:
                for version in task["versions"]:
                    for file in version["files"]:
                        relative = file["href"].removeprefix("./artifacts/")
                        file["href"] = signed_path(cfg,"/preview/"+unquote(relative),expiry)
            return board_script(board)
        return web.Response(text=await asyncio.to_thread(sign_snapshot),content_type="application/javascript",headers=headers)
    @routes.get("/preview/{task:T[0-9]+}/{ver:v[0-9]+}/{name}",name="preview")
    @routes.get("/artifacts/{task:T[0-9]+}/{ver:v[0-9]+}/{name}")
    async def artifact(req):
        name = req.match_info["name"]
        if Path(name).name!=name or any(c in name for c in "/\\:"):
            raise web.HTTPNotFound()
        path = safe_data_path(root,"artifacts/{task}/{ver}/{name}".format_map(req.match_info))
        if not path.is_relative_to(root/"artifacts") or not path.is_file():
            raise web.HTTPNotFound()
        inline = req.match_info.route.name=="preview" and path.suffix.lower() in (".pdf",".html")
        csp = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
        if inline and path.suffix.lower()==".pdf":
            csp = "default-src 'none'; object-src 'self'; frame-ancestors 'self'"
        return web.FileResponse(path,headers={"Content-Disposition":"inline" if inline else "attachment",
            "X-Content-Type-Options":"nosniff","Content-Security-Policy":csp,
            "Cache-Control":"private, no-store","Referrer-Policy":"no-referrer"})
    @routes.get("/calendar.ics")
    async def ics(req):
        return web.Response(body=calendar_bytes(db.rows("SELECT * FROM todos WHERE status IN ('open','pending_confirmation') OR updated_at>=?",(time.time()-30*86400,)),zone),content_type="text/calendar")
    app.add_routes(routes)
    return app
