import asyncio, base64, hashlib, json, logging
import os, time
from datetime import datetime
from email.message import Message
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import websockets
from aibot import WSClient, WSClientOptions, decrypt_file

from .config import signed_path, is_loopback_host, is_sender_allowed, safe_data_path
from .ingest import attachment_scope, store_attachment, public_stream
from .scheduler import AmbiguousDeliveryError, DeliveryRejected, guarded_loop
from .schemas import InboundEnvelope

async def attachment(inbox, env, url, name, aes=None):
    async with httpx.AsyncClient(trust_env=False) as client:
        async with public_stream(client,url) as response:
            response.raise_for_status()
            headers = Message()
            headers["Content-Disposition"] = response.headers.get("Content-Disposition","")
            async def chunks():
                if aes:
                    yield decrypt_file(await response.aread(),aes)
                else:
                    async for chunk in response.aiter_bytes():
                        yield chunk
            env.attachments.append(await store_attachment(inbox.cfg["data_dir"],headers.get_filename() or name,chunks(),datetime.fromtimestamp(env.created_at)))

def preview_link(cfg,item):
    base = cfg.get("web",{}).get("public_base_url","").rstrip("/")
    if base:
        return base+signed_path(cfg,"/preview/"+item["rel_path"].removeprefix("artifacts/"))
    return ""

class OneBot:
    def __init__(self, inbox):
        self.inbox, self.cfg = inbox, inbox.cfg["onebot"]
        self.ws, self.pending = None, {}

    async def api(self, action, **params):
        if not self.ws:
            raise ConnectionError("QQ 未连接")
        echo = uuid4().hex
        future = self.pending[echo] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(45):
                await self.ws.send(json.dumps(dict(action=action, params=params, echo=echo)))
                frame = await future
            if frame.get("retcode") != 0:
                raise DeliveryRejected(f"QQ 拒绝操作 {action} ({frame.get('retcode')})")
            return frame.get("data") or {}
        except (websockets.ConnectionClosed, OSError) as exc:
            raise AmbiguousDeliveryError(action) from exc
        finally:
            self.pending.pop(echo,None)

    async def receive(self, f):
        if not is_sender_allowed(self.inbox.cfg,"qq",f.get("user_id")):
            return
        group, uid = f.get("group_id"), str(f["user_id"])
        if group and str(group) not in map(str,self.inbox.cfg["whitelist"]["qq_groups"]):
            return
        parts = f["message"]
        if isinstance(parts,str):
            parts = [{"type":"text","data":{"text":parts}}]
        def data(kind):
            return [p["data"] for p in parts if p["type"]==kind]
        text = "".join(p["text"] for p in data("text")).strip()
        prefix = self.cfg["group_prefix"]
        if group and not (text.startswith(prefix) or any(str(p["qq"])==str(f.get("self_id")) for p in data("at"))):
            return
        chat = f"qq:group:{group}" if group else "qq:private:"+uid
        env = InboundEnvelope(channel="qq",chat_key=chat,sender_id=uid,msg_id=str(f["message_id"]),
            reply_to_msg_id=next((str(p["id"]) for p in data("reply")),None),raw_text=text.removeprefix(prefix).strip(),
            created_at=f.get("time",int(time.time())))
        async def prepare(env):
            for p in data("image")+data("file"):
                with attachment_scope(env,p.get("name","QQ 附件")):
                    url = p.get("url")
                    if not url:
                        file_id = p.get("file_id") or p["file"]
                        info = (await self.api("get_group_file_url",group_id=group,file_id=file_id) if group else
                                await self.api("get_private_file_url",user_id=int(uid),file_id=file_id))
                        url = info["url"]
                    await attachment(self.inbox,env,url,p.get("name") or p.get("file") or "图片.jpg")
            return env
        await self.inbox.submit(env,prepare if data("image")+data("file") else None,
            forward_nodes=[p for p in parts if p["type"]=="forward"],get_forward_msg=lambda id:self.api("get_forward_msg",id=id))

    @guarded_loop
    async def run(self):
        handlers = set()
        async def receive(f):
            try:
                await self.receive(f)
            except Exception:
                logging.getLogger("datongling").warning("QQ 入站处理失败")
        token = os.getenv(self.cfg["access_token_env"])
        try:
            async with websockets.connect(self.cfg["ws_url"],additional_headers={"Authorization":"Bearer "+token} if token else {}) as ws:
                self.ws = ws
                async for raw in ws:
                    f = json.loads(raw)
                    future = self.pending.get(f.get("echo"))
                    if future and not future.done():
                        future.set_result(f)
                    elif f.get("post_type")=="message":
                        job = asyncio.create_task(receive(f))
                        handlers.add(job)
                        job.add_done_callback(handlers.discard)
        finally:
            self.ws = None
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(AmbiguousDeliveryError())
            for job in handlers:
                job.cancel()
            await asyncio.gather(*handlers,return_exceptions=True)
        await asyncio.sleep(2)

    async def send(self, row):
        _, kind, target = row["chat_key"].split(":",2)
        dest = {"group_id" if kind=="group" else "user_id":int(target)}
        remote = self.cfg.get("cross_container",not is_loopback_host(urlsplit(self.cfg["ws_url"]).hostname))
        accepted, receipts = False, []
        text = row['text_body']
        try:
            for item in json.loads(row["files_json"]):
                path = safe_data_path(self.inbox.cfg["data_dir"],item["rel_path"])
                if remote and path.stat().st_size > 20*1024**2:
                    if url := preview_link(self.inbox.cfg,item):
                        text += "\n"+url
                        continue
                    raise ValueError("跨机文件超过 20 MB")
                file = "base64://"+base64.b64encode(path.read_bytes()).decode() if remote else str(path)
                ack = await self.api(f"upload_{kind}_file",**dest,file=file,name=item["name"])
                accepted = True
                if "message_id" in ack:
                    receipts.append(ack["message_id"])
            ack = await self.api(f"send_{kind}_msg",**dest,message=text,auto_escape=True)
            return receipts + ([ack["message_id"]] if "message_id" in ack else [])
        except Exception as exc:
            if accepted:
                raise AmbiguousDeliveryError() from exc
            raise

class WeCom:
    def __init__(self, inbox):
        self.inbox, cfg = inbox, inbox.cfg["wecom"]
        self.ready = asyncio.Event()
        self.client = WSClient(WSClientOptions(bot_id=os.environ[cfg["bot_id_env"]],secret=os.environ[cfg["secret_env"]],
            ws_url=cfg["ws_url"],max_reconnect_attempts=0,logger=logging.getLogger("datongling.wecom")))
        self.client.on("message",self.receive)
        self.client.on("authenticated",self.ready.set)
        self.client.on("error",lambda exc: logging.getLogger("datongling").warning("企微连接或入站处理失败"))

    @guarded_loop
    async def run(self):
        manager, url = self.client._ws_manager, self.inbox.cfg["wecom"]["ws_url"]
        try:
            if urlsplit(url).scheme=="ws":
                if not is_loopback_host(urlsplit(url).hostname):
                    raise ValueError("明文企微连接仅支持回环")
                manager._ws = await websockets.connect(url)
                await manager._send_auth()
                manager._receive_task = asyncio.create_task(manager._receive_loop())
            else:
                await self.client.connect()
            if manager._receive_task:
                async with asyncio.timeout(15):
                    await self.ready.wait()
                await asyncio.shield(manager._receive_task)
        finally:
            self.ready.clear()
            self.client._started = False
            manager._stop_heartbeat()
            await manager._cleanup_ws()
        await asyncio.sleep(2)

    async def receive(self, frame):
        b = frame.get("body",{})
        if not is_sender_allowed(self.inbox.cfg,"wecom",b.get("from",{}).get("userid")):
            return
        uid, target = b["from"]["userid"], b.get("chatid") or b["from"]["userid"]
        parts = b.get("mixed",{}).get("msg_item",[b])
        env = InboundEnvelope(channel="wecom",chat_key="wecom:"+target,sender_id=uid,msg_id=b["msgid"],
            reply_to_msg_id=b.get("quote",{}).get("msgid"),created_at=int(b.get("create_time",time.time())),
            raw_text="\n".join(p["text"]["content"] for p in parts if p.get("msgtype")=="text"))
        for part in parts:
            if transcript := part.get("voice",{}).get("content"):
                env.raw_text += "\n【语音转写】"+transcript
        async def prepare(env):
            for p in parts:
                if (v := p.get("file") or p.get("image")):
                    with attachment_scope(env,v.get("filename","企微附件")):
                        await attachment(self.inbox,env,v["url"],v.get("filename") or ("图片.jpg" if "image" in p else "附件.bin"),v.get("aeskey"))
            return env
        await self.inbox.submit(env,prepare if any("file" in p or "image" in p for p in parts) else None)

    async def upload(self, path):
        async def call(step, **body):
            frame = await self.client.reply({"headers":{"req_id":uuid4().hex}},body,"aibot_upload_media_"+step)
            return frame.get("body",{})
        size, chunk = path.stat().st_size, 512*1024
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream,'md5').hexdigest()
        init = await call("init",md5=digest,type="file",filename=path.name,total_size=size,total_chunks=(size+chunk-1)//chunk)
        ident = init["upload_id"]
        with path.open("rb") as stream:
            for i, block in enumerate(iter(lambda:stream.read(chunk),b"")):
                await call("chunk",upload_id=ident,chunk_index=i,base64_data=base64.b64encode(block).decode())
        return (await call("finish",upload_id=ident))["media_id"]

    async def send(self, row):
        if not self.ready.is_set():
            raise ConnectionError("企微未认证")
        chat, text, receipts = row["chat_key"].split(":",1)[1], row["text_body"], []
        async def send(kind, **body):
            ack = await self.client.send_message(chat,{"msgtype":kind,kind:body})
            if msg := (ack.get("body",{}).get("msgid") or ack.get("body",{}).get("message_id")):
                receipts.append(msg)
        for item in json.loads(row["files_json"]):
            try:
                media = await self.upload(safe_data_path(self.inbox.cfg["data_dir"],item["rel_path"]))
                await send("file",media_id=media)
            except (RuntimeError,OSError) as exc:
                if not str(exc).startswith("Reply ack error:"):
                    raise AmbiguousDeliveryError() from exc
                text += "\n"+(preview_link(self.inbox.cfg,item) or "已保存至服务端本地工作台，请在电脑端打开查看。")
        try:
            await send("markdown",content=text)
        except (RuntimeError,OSError) as exc:
            if str(exc).startswith("Reply ack error:") and not json.loads(row["files_json"]):
                raise ConnectionRefusedError("企微拒绝发送") from exc
            raise AmbiguousDeliveryError() from exc
        return receipts
