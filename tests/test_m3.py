import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from datongling.config import load_config
from datongling.db import Database
from datongling.scheduler import Scheduler, AmbiguousDeliveryError

ZONE = ZoneInfo("Asia/Shanghai")

@pytest.fixture
def app(tmp_path):
    cfg = load_config(tmp_path)
    return Database.startup(cfg["data_dir"] / "assistant.db"), cfg

def test_timeline(app):
    db, cfg = app
    clock = [datetime(2027, 1, 31, 23, 45, tzinfo=ZONE).timestamp()]
    sched = Scheduler(db, cfg, {}, lambda: clock[0])
    due = int(clock[0] + 900)
    db.create_todo("web:local", "月末关账", due, priority="high")
    for stage, offset in enumerate((-900, 0, 1800), 1):
        clock[0] = due + offset
        sched.tick()
        sched.tick()
        assert db.one("SELECT count(*) FROM deliveries WHERE dedupe_key LIKE 'rem:%'")[0] == stage
        assert db.one("SELECT notified_stage FROM todos")[0] == stage
    clock[0] += 18000
    sched.tick()
    assert len(db.rows("SELECT * FROM deliveries WHERE dedupe_key LIKE 'rem:%'")) == 3

def test_resume_and_digest(app):
    db, cfg = app
    clock = [datetime(2027, 2, 1, 3, 30, tzinfo=ZONE).timestamp()]
    sched = Scheduler(db, cfg, {}, lambda: clock[0])
    sched.tick()
    db.create_todo("qq:private:1", "旧账", int(clock[0])+300)
    db.create_todo("qq:private:1", "新账", int(clock[0])+4*3600)
    clock[0] += 5*3600
    sched.tick()
    rows = db.rows("SELECT * FROM deliveries WHERE status='pending'")
    assert len(rows) == 2
    assert any("【补发原定 07:30 提醒】" in r["text_body"] for r in rows)
    assert any("早报" in r["text_body"] and "旧账" in r["text_body"] for r in rows)
    clock[0] += 13*3600
    sched.tick()
    assert db.one("SELECT markdown_line FROM events WHERE kind='digest' AND markdown_line LIKE '%晚报%'")

def test_empty_digest(app):
    db, cfg = app
    for hour in (8,21):
        Scheduler(db,cfg,{},lambda: datetime(2027,1,1,hour,30,tzinfo=ZONE).timestamp()).tick()
    assert not db.rows("SELECT * FROM deliveries")

from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer
from datongling.ingest import Inbox
from datongling.web_local import create_app
from datongling.adapters import OneBot, WeCom
import websockets
from contextlib import asynccontextmanager

@pytest.mark.asyncio
async def test_web(app, monkeypatch):
    db, cfg = app
    inbox = Inbox(db,cfg)
    monkeypatch.delenv("WEB_TOKEN",raising=False)
    cfg["web"]["host"] = "0.0.0.0"
    with pytest.raises(ValueError):
        create_app(inbox)
    monkeypatch.setenv("WEB_TOKEN","workbench")
    monkeypatch.setenv("CALENDAR_TOKEN","calendar")
    monkeypatch.setenv("KIMI_API_KEY","")
    async with TestClient(TestServer(create_app(inbox))) as client:
        assert (await client.get("/api/state")).status==401
        assert (await client.post("/api/ask",json={"text":"bad"})).status==401
        assert (await client.get("/calendar.ics?token=calendar")).status==200
        client.session.headers["Authorization"]="Bearer workbench"
        assert "工作台" in await (await client.get("/")).text()
        data=FormData()
        data.add_field("text","读附件")
        for name in ["a.txt","b.txt"]:
            data.add_field("file",name.encode(),filename=name)
        resp=await client.post("/api/ask",data=data)
        assert (await resp.json())["result"]==1
        msg=db.one("SELECT * FROM messages")
        assert len(json.loads(msg["attachments_json"]))==2
        for i in range(10):
            resp=await client.post("/api/ask",json={"text":"读附件","msg_id":msg["msg_id"]})
            assert resp.status==200
        assert db.one("SELECT count(*) FROM tasks")[0]==db.one("SELECT count(*) FROM messages")[0]==1
        db.create_todo("web:local","会议",1796200000)
        resp=await client.post("/api/ask",json={"text":"待办"})
        assert "会议" in (await resp.json())["result"]
        resp=await client.post("/api/todos/1/action",json={"action":"+2h"})
        assert "已改期" in (await resp.json())["result"]
        resp=await client.post("/api/todos/1/action",json={"action":"ok"})
        assert "已完成" in (await resp.json())["result"]
        root=cfg["data_dir"]
        artifact=root/"artifacts/T001/v1/ok.txt"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"verified")
        assert await (await client.get("/artifacts/T001/v1/ok.txt")).read()==b"verified"
        assert (await client.get("/artifacts/T001/v1/..%5C..%5Cassistant.db")).status>=400
        secret="unit-test-key"
        resp=await client.post("/api/config/keys",json={"provider":"kimi","key":secret})
        assert resp.status==200 and secret not in await resp.text()
        assert secret in (cfg["home"]/".env").read_text()
        resp=await client.get("/api/state")
        assert secret not in await resp.text() and "已配置" in (await resp.json())["keys"]["kimi"]

@pytest.mark.asyncio
async def test_outbox_manual(app, monkeypatch):
    db,cfg=app
    class Sender:
        count=0
        async def send(self,row):
            self.count+=1
            assert json.loads(row["files_json"])==["immutable-file"]
            if self.count==1:
                raise AmbiguousDeliveryError()
            return ["receipt"]
    sender=Sender()
    ident=db.create_task("qq:private:1","成品","doc")
    db.enqueue_delivery("asset","qq:private:1","交付",["immutable-file"],ident)
    db.claim_delivery()
    db=Database.startup(db.path)
    assert db.one("SELECT status FROM deliveries")[0]=="unknown"
    sched=Scheduler(db,cfg,{"qq":sender})
    monkeypatch.delenv("WEB_TOKEN",raising=False)
    async with TestClient(TestServer(create_app(Inbox(db,cfg)))) as client:
        for outcome in ("unknown","sent"):
            assert not await sched.deliver()
            assert (await client.post("/api/deliveries/asset/retry")).status==200
            assert await sched.deliver()
            assert db.one("SELECT status FROM deliveries")[0]==outcome
    assert db.find_reply("qq:private:1","receipt")["id"]==ident
    assert db.one("SELECT count(*) FROM llm_usage")[0]==0

@asynccontextmanager
async def running(adapter):
    job=asyncio.create_task(adapter.run())
    try:
        async with asyncio.timeout(10):
            yield
    finally:
        job.cancel()
        await asyncio.gather(job,return_exceptions=True)

@pytest.mark.asyncio
async def test_onebot_ws(app):
    db,cfg=app
    cfg["whitelist"]["qq_users"]=["7"]
    cfg["whitelist"]["qq_groups"]=["42"]
    seen=[]
    inbox=Inbox(db,cfg)
    bot=OneBot(inbox)
    chat="qq:group:42"
    ident=db.create_task(chat,"原稿","doc")
    db.one("UPDATE tasks SET status='done' WHERE id=?",(ident,),write=True)
    path=cfg["data_dir"]/"artifacts/demo.txt"
    path.write_bytes(b"hi")
    files=[{"name":"demo.txt","rel_path":"artifacts/demo.txt"}]
    db.enqueue_delivery("first",chat,"成品",files,ident)
    async def server(ws):
        async for raw in ws:
            f=json.loads(raw)
            action,p=f["action"],f["params"]
            seen.append(action)
            data={}
            if action=="upload_group_file":
                if len(seen)>5:
                    await ws.close()
                    return
                assert p["file"]==str(path) and p["group_id"]==42
            elif action=="send_group_msg":
                data={"message_id":987}
            elif action=="get_forward_msg":
                i=int(p["id"])
                seg={"type":"forward","data":{"id":str(i+1)}} if i<3 else {"type":"text","data":{"text":"参考资料"}}
                data={"messages":[{"content":[seg],"time":1700000000}]}
            await ws.send(json.dumps({"echo":f["echo"],"retcode":0,"data":data}))
            if action=="send_group_msg":
                event=dict(post_type="message",user_id=7,group_id=42,self_id=88,message_id=5,message=[
                    {"type":"text","data":{"text":"/dt 修订"}},{"type":"reply","data":{"id":"987"}},
                    {"type":"forward","data":{"id":"1"}}])
                await ws.send(json.dumps({**event,"user_id":8}))
                await ws.send(json.dumps({**event,"group_id":43}))
                await ws.send(json.dumps({**event,"message":[{"type":"text","data":{"text":"闲聊"}}]}))
                for i in range(10):
                    await ws.send(json.dumps(event))
    async with websockets.serve(server,"127.0.0.1",0) as ws:
        cfg["onebot"]["ws_url"]=f"ws://127.0.0.1:{ws.sockets[0].getsockname()[1]}"
        async with running(bot):
            while bot.ws is None:
                await asyncio.sleep(.01)
            sched=Scheduler(db,cfg,{"qq":bot})
            assert await sched.deliver()
            while not (msg:=db.one("SELECT * FROM messages WHERE attachments_json!='[]'")):
                await asyncio.sleep(.01)
            assert seen.count("get_forward_msg")==3
            material=cfg["data_dir"]/json.loads(msg["attachments_json"])[0]["rel_path"]
            assert "参考资料" in material.read_text("utf8")
            assert db.one("SELECT count(*) FROM messages")[0]==1
            assert db.find_reply(chat,msg["reply_to_msg_id"])["id"]==ident
            db.enqueue_delivery("break",chat,"文件",files,ident)
            await sched.deliver()
            assert db.one("SELECT status FROM deliveries WHERE dedupe_key='break'")[0]=="unknown"
            assert not await sched.deliver()

@pytest.mark.asyncio
@pytest.mark.parametrize("tls",[False,True])
async def test_wecom_sdk_ws(app,monkeypatch,tls):
    db,cfg=app
    cfg["whitelist"]["wecom_users"]=["alice"]
    monkeypatch.setenv("WECOM_BOT_ID","fixture")
    monkeypatch.setenv("WECOM_BOT_SECRET","fixture")
    seen=[]
    async def server(ws):
        async for raw in ws:
            f=json.loads(raw)
            cmd=f["cmd"]
            seen.append(cmd)
            body={"aibot_upload_media_init":{"upload_id":"upload"},"aibot_upload_media_finish":{"media_id":"media"},
                  "aibot_send_msg":{"msgid":"response"}}.get(cmd,{})
            await ws.send(json.dumps({"headers":f["headers"],"errcode":0,"body":body}))
            if cmd=="aibot_subscribe":
                for who in ("unauthorized","alice"):
                    b={"msgid":"incoming","from":{"userid":who},"msgtype":"text","text":{"content":"待办"},"chatid":"group"}
                    await ws.send(json.dumps({"cmd":"aibot_msg_callback","headers":{"req_id":"event"},"body":b}))
            if cmd=="aibot_send_msg":
                assert f["body"]["chatid"]=="group"
    ssl_context=None
    if tls:
        import ssl, ipaddress
        from datetime import UTC, timedelta
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from aibot import ws as sdk
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        name=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,"localhost")])
        now=datetime.now(UTC)
        cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).serial_number(1).public_key(key.public_key())
              .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(hours=1))
              .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),False)
              .sign(key,hashes.SHA256()))
        pem,priv=cfg["home"]/"test.pem",cfg["home"]/"key.pem"
        pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        priv.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        ssl_context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(pem,priv)
        monkeypatch.setattr(sdk,"_SSL_CONTEXT",ssl.create_default_context(cafile=str(pem)))
    async with websockets.serve(server,"127.0.0.1",0,ssl=ssl_context) as ws:
        cfg["wecom"]["ws_url"]=("wss" if tls else "ws")+f"://127.0.0.1:{ws.sockets[0].getsockname()[1]}"
        bot=WeCom(Inbox(db,cfg))
        async with running(bot):
            while not db.one("SELECT 1 FROM deliveries"):
                await asyncio.sleep(.01)
            sched=Scheduler(db,cfg,{"wecom":bot})
            await sched.deliver()
            (cfg["data_dir"]/"artifacts/test.txt").write_bytes(b"abc")
            db.enqueue_delivery("file","wecom:group","附件",[{"rel_path":"artifacts/test.txt","name":"test.txt"}])
            await sched.deliver()
            assert seen==["aibot_subscribe","aibot_send_msg","aibot_upload_media_init","aibot_upload_media_chunk",
                          "aibot_upload_media_finish","aibot_send_msg","aibot_send_msg"]
            assert db.one("SELECT sender_id FROM messages")[0]=="alice"
            assert db.one("SELECT count(*) FROM deliveries WHERE status='sent'")[0]==2


def test_cli(app):
    import os
    import sys
    import subprocess
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from datongling.config import ROOT
    db,cfg=app
    calls=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            response={"choices":[{"message":{"content":json.dumps({"intent":"qa","title":"汇总","reply_text":"已核对"})}}]}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())
    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        home=cfg["home"]
        template=(ROOT/"config.example.toml").read_text("utf8")
        (home/"config.toml").write_text(template.replace("https://api.deepseek.com",f"http://127.0.0.1:{server.server_port}"),encoding="utf8")
        test_env=dict(os.environ,DATONGLING_HOME=str(home),PYTHONUTF8="1",DEEPSEEK_API_KEY="fixture",NO_PROXY="127.0.0.1")
        def cli(*args):
            return subprocess.run([sys.executable,"-m","datongling",*args],env=test_env,capture_output=True,
                                  text=True,encoding="utf-8",check=True,timeout=30).stdout
        try:
            paths=[home/"a.txt",home/"b.txt"]
            for p in paths:
                p.write_text(p.name,encoding="utf8")
            assert "已核对" in cli("ask","汇总","-f",*paths)
            assert len(calls)==1 and all(p.name in str(calls[0]) for p in paths)
            db.create_todo("cli:local","报账",1800000000)
            assert "报账" in cli("todo") and "已完成" in cli("todo","#1","ok")
            cli("rebuild")
            assert (cfg["data_dir"]/"calendar.ics").is_file() and list((cfg["data_dir"]/"journals").glob("*.md"))
        finally:
            server.shutdown()
            thread.join()

def test_waiting_and_digest_contents(app):
    db,cfg=app
    now=int(datetime(2027,4,30,21,30,tzinfo=ZONE).timestamp())
    task=db.create_task("web:local","报告","doc",now=now)
    db.one("UPDATE tasks SET status='done' WHERE id=?",(task,),write=True)
    db.one("""INSERT INTO task_revisions(task_id,version,instruction,structured_spec,artifacts_json,model_used,created_at)
        VALUES(?,1,'','{}',?,'model',?)""",(task,json.dumps([{"name":"四月报告.pdf"}]),now),write=True)
    t=db.create_todo("web:local","结算",now)
    db.update_todo("web:local",t,"done",now)
    db.create_todo("web:local","假日安排",now+86400,all_day=True)
    waiting=db.create_task("web:local","追问","qa",now=now)
    db.one("UPDATE tasks SET status='waiting_user',expires_at=? WHERE id=?",(now,waiting),write=True)
    Scheduler(db,cfg,{},lambda:now).tick()
    body=db.one("SELECT text_body FROM deliveries")[0]
    assert all(x in body for x in ["报告","四月报告.pdf","结算","明日","假日安排"])
    assert db.one("SELECT status FROM tasks WHERE id=?",(waiting,))[0]=="cancelled"


@pytest.mark.asyncio
async def test_download_decrypt_and_fallback(app,monkeypatch):
    import base64
    from aiohttp import web
    from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
    db,cfg=app
    monkeypatch.setenv("WECOM_BOT_ID","fixture")
    monkeypatch.setenv("WECOM_BOT_SECRET","fixture")
    cfg["whitelist"]["wecom_users"]=["alice"]
    key=bytes(range(32))
    cipher=Cipher(algorithms.AES(key),modes.CBC(key[:16])).encryptor()
    encrypted=cipher.update(b"file"+bytes([12])*12)+cipher.finalize()
    async def download(req):
        return web.Response(body=encrypted)
    webapp=web.Application()
    webapp.router.add_get("/attachment",download)
    def resolve(url,addresses):
        assert url.startswith("http://fixture.example:")
        return ["127.0.0.1"]
    monkeypatch.setattr("datongling.ingest.validate_external_url",resolve)
    bot=WeCom(Inbox(db,cfg))
    async with TestServer(webapp) as server:
        await bot.receive({"body":{"from":{"userid":"alice"},"msgid":"m1","msgtype":"file","file":{
            "url":f"http://fixture.example:{server.port}/attachment","aeskey":base64.b64encode(key).decode(),"filename":"notes.txt"}}})
    item=json.loads(db.one("SELECT attachments_json FROM messages")[0])[0]
    assert (cfg["data_dir"]/item["rel_path"]).read_bytes()==b"file"
    sent=[]
    async def restricted(path):
        raise RuntimeError("Reply ack error: file forbidden")
    async def send_message(chat,body):
        sent.append(body)
        return {"body":{"msgid":"fallback"}}
    monkeypatch.setattr(bot,"upload",restricted)
    monkeypatch.setattr(bot.client,"send_message",send_message)
    bot.ready.set()
    result=await bot.send(dict(chat_key="wecom:alice",text_body="归档完成",files_json=json.dumps([{"rel_path":"artifacts/T001/v1/result.txt"}])))
    assert result==["fallback"]
    assert "归档完成" in sent[0]["markdown"]["content"] and "请在电脑端打开查看" in sent[0]["markdown"]["content"]

def test_source_budget_and_history(app):
    from datongling.config import ROOT
    from datongling.engine import history, Clarify
    modules=list((ROOT/"datongling").glob("*.py"))
    assert 13 <= len(modules) <= 14 and sum(len(p.read_bytes().splitlines()) for p in modules)<=3200
    db,cfg=app
    ident=db.create_task("web:local","稿","doc")
    task=db.claim_task()
    db.add_revision(ident,task["lease_token"],"原稿",{"text":"中"*900},[],"test")
    parent=db.one("SELECT * FROM tasks WHERE id=?",(ident,))
    assert "中"*900 in history(db,parent)
    db.one("UPDATE task_revisions SET structured_spec=?",(json.dumps({"text":"中"*2100}),),write=True)
    with pytest.raises(Clarify):
        history(db,parent)


def test_serve(app,monkeypatch):
    from aiohttp import ClientSession,web
    from datongling.__main__ import serve
    db,cfg=app
    db.enqueue_delivery("interrupted","web:local","需核对")
    db.claim_delivery()
    cfg["web"]["port"]=0
    monkeypatch.delenv("WEB_TOKEN",raising=False)
    def run(application,*,sock,**opts):
        async def session():
            runner=web.AppRunner(application)
            await runner.setup()
            await web.SockSite(runner,sock).start()
            url=f"http://127.0.0.1:{sock.getsockname()[1]}"
            try:
                async with ClientSession() as client, asyncio.timeout(5):
                    assert (await client.post(url+"/api/ask",json={"text":"待办"})).status==200
                    while True:
                        state=await (await client.get(url+"/api/state")).json()
                        if {row["status"] for row in state["deliveries"]}=={"sent","unknown"}:
                            break
                        await asyncio.sleep(.05)
            finally:
                await runner.cleanup()
        asyncio.run(session())
    monkeypatch.setattr(web,"run_app",run)
    serve(Inbox(db,cfg))

@pytest.mark.asyncio
async def test_connect_retries(app):
    class Offline:
        async def send(self,row):
            raise ConnectionRefusedError()
    db,cfg=app
    clock=[10000000]
    db.enqueue_delivery("retry","qq:private:1","消息")
    scheduler=Scheduler(db,cfg,{"qq":Offline()},lambda:clock[0])
    for attempt in range(1,5):
        assert await scheduler.deliver()
        assert not await scheduler.deliver()
        row=db.one("SELECT * FROM deliveries")
        assert row["attempts"]==attempt
        if attempt<4:
            clock[0]+=2**attempt
            assert row["next_retry_at"]==clock[0]
    assert row["status"]=="failed"


def test_restart_with_pending_reminder(app):
    db,cfg=app
    due=int(datetime(2027,5,1,14,0,tzinfo=ZONE).timestamp())
    db.create_todo("web:local","报销",due)
    def resume(delta):
        Scheduler(db,cfg,{},lambda:due+delta).tick()
        return db.one("SELECT text_body,status FROM deliveries WHERE dedupe_key LIKE 'rem:%'")
    assert "补发" not in resume(0)[0]
    assert list(resume(7200))==["【补发原定 14:00 提醒】到点提醒 #1 报销","pending"]
    assert resume(7201)[1]=="superseded"

@pytest.mark.asyncio
async def test_shutdown_releases_engine_lease(app):
    from datongling.engine import Engine
    db,cfg=app
    task=db.create_task("web:local","汇总","qa")
    started=asyncio.Event()
    class Router:
        async def call(self,*args):
            started.set()
            await asyncio.Future()
    job=asyncio.create_task(Engine(db,cfg,Router()).run_once())
    await asyncio.wait_for(started.wait(),3)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert db.claim_task()["id"]==task
