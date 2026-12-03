import asyncio, base64, hashlib, json, logging, os, time
from urllib.parse import urlsplit
from uuid import uuid4

import websockets
from aibot import WSClient, WSClientOptions

from . import attachment, preview_link, text_chunks
from ..config import is_loopback_host, is_sender_allowed, safe_data_path
from ..ingest import attachment_scope
from ..scheduler import AmbiguousDeliveryError, guarded_loop
from ..schemas import InboundEnvelope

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
        accepted = False
        async def send(kind, **body):
            nonlocal accepted
            ack = await self.client.send_message(chat,{"msgtype":kind,kind:body})
            accepted = True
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
            for chunk in text_chunks(text, 20480):
                await send("markdown",content=chunk)
        except Exception as exc:
            if str(exc).startswith("Reply ack error:") and not accepted:
                raise ConnectionRefusedError("企微拒绝发送") from exc
            raise AmbiguousDeliveryError() from exc
        return receipts
