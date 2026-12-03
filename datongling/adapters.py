import asyncio, base64, json, logging, os, time
from urllib.parse import urlsplit
from uuid import uuid4

import websockets

from .channels import attachment, preview_link, text_chunks
from .channels.wecom import WeCom
from .config import is_loopback_host, is_sender_allowed, safe_data_path
from .ingest import attachment_scope
from .scheduler import AmbiguousDeliveryError, DeliveryRejected, guarded_loop
from .schemas import InboundEnvelope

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
            # OneBot bridges have different limits. Keep plain-text sends within 4 KB.
            for chunk in text_chunks(text, 4000):
                ack = await self.api(f"send_{kind}_msg",**dest,message=chunk,auto_escape=True)
                accepted = True
                if "message_id" in ack:
                    receipts.append(ack["message_id"])
            return receipts
        except Exception as exc:
            if accepted:
                raise AmbiguousDeliveryError() from exc
            raise
