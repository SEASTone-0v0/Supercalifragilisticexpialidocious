import asyncio
import base64
import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import fitz
import httpx
import trafilatura
from docx import Document
from openpyxl import load_workbook
from PIL import Image

from .config import is_sender_allowed, safe_data_path, validate_external_url, wrap_untrusted
from .exporter import refresh_views
from .schemas import AttachmentRef
from .timeparse import try_handle_quick_command


async def fetch_article(url, transport=None):
    async with asyncio.timeout(15):
        for _ in range(6):
            target = httpx.URL(url)
            ips = await asyncio.to_thread(validate_external_url, str(target), addresses=True)
            # A fresh pool also isolates certificates for hosts sharing a CDN IP.
            async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False) as client:
                async with client.stream("GET", target.copy_with(host=ips[0]),
                        headers={"Host": target.netloc.decode(), "Accept-Encoding": "identity"},
                        extensions={"sni_hostname": target.raw_host.decode()}) as res:
                    if res.has_redirect_location:
                        url = urljoin(str(target), res.headers["location"])
                        continue
                    res.raise_for_status()
                    if res.headers.get("content-encoding", "identity") != "identity":
                        raise ValueError("网页返回不支持的压缩编码")
                    body = bytearray()
                    async for chunk in res.aiter_bytes(65536):
                        if len(body) + len(chunk) > 15_000_000:
                            raise ValueError("网页超过 15 MB")
                        body.extend(chunk)
                    article = await asyncio.to_thread(trafilatura.extract, bytes(body))
                    return wrap_untrusted(str(target), article or "")
    raise ValueError("网页重定向超过五跳")


async def store_attachment(root, name, chunks, created_at):
    ext = Path(name).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
        ext = ".bin"
    folder = safe_data_path(root, "inbox/" + created_at.strftime("%Y%m"))
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    out = NamedTemporaryFile(dir=folder, delete=False)
    temp = Path(out.name)
    try:
        async with asyncio.timeout(45):
            with out:
                async for chunk in chunks:
                    digest.update(chunk)
                    out.write(chunk)
            sha = digest.hexdigest()
            path = safe_data_path(root, folder / (sha[:32] + ext))
            if path.exists():
                with path.open("rb") as old:
                    if hashlib.file_digest(old,"sha256").hexdigest() != sha:
                        raise ValueError("收件缓存摘要冲突")
            else:
                os.replace(temp, path)
            return AttachmentRef(name=name, rel_path=path.relative_to(root).as_posix(), sha256=sha)
    finally:
        temp.unlink(missing_ok=True)


async def expand_forward(nodes, get_forward_msg):
    lines, times, seen = [], [], set()
    count = 0

    async def visit(items, depth):
        nonlocal count
        for entry in items:
            if count >= 200:
                break
            count += 1
            node = entry.get("data", entry)
            ts = node.get("time")
            who = node.get("nickname") or node.get("sender", {}).get("nickname", "未知")
            segments = node.get("content", node.get("message", []))
            if entry.get("type") == "forward":
                segments = [entry]
            if isinstance(segments, str):
                segments = [{"type": "text", "data": {"text": segments}}]
            for segment in segments:
                data = segment.get("data", {})
                if segment["type"] == "text":
                    lines.append(f"【转发·{who}·{ts}】{data.get('text','')}")
                    if ts is not None:
                        times.append(int(ts))
                elif segment["type"] == "node" and depth < 4:
                    await visit([segment],depth+1)
                elif (segment["type"] == "forward" and depth < 4 and count < 200
                      and len(seen) < 200 and data["id"] not in seen):
                    seen.add(data["id"])
                    result = await get_forward_msg(data["id"])
                    await visit(result.get("data", result)["messages"], depth+1)
    async with asyncio.timeout(45):
        await visit(nodes, 1)
    return wrap_untrusted("QQ合并转发", "\n".join(lines)), min(times, default=None)


def picture(data):
    return "data:image/png;base64," + base64.b64encode(data).decode()


def extract_attachment(root, ref):
    path = safe_data_path(root, ref.rel_path)
    texts, images = [], []
    ext = path.suffix.lower()
    if ext == ".pdf":
        with fitz.open(path) as pdf:
            for page in pdf:
                text = page.get_text()
                texts.append(text)
                if len(images) < 15 and len("".join(text.split())) < 30 and (page.get_image_info() or page.get_drawings()):
                    images.append(picture(page.get_pixmap(dpi=150).tobytes("png")))
    elif ext == ".docx":
        doc = Document(path)
        for p in doc.paragraphs:
            style = re.fullmatch(r"Heading ([1-9])", p.style.name)
            texts.append(("#"*int(style[1])+" " if style else "") + p.text)
        for table in doc.tables:
            for i, row in enumerate(table.rows):
                texts.append("| " + " | ".join(c.text for c in row.cells) + " |")
                if i == 0:
                    texts.append("|" + "---|"*len(row.cells))
    elif ext == ".xlsx":
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            for sheet in book:
                rows = sheet.values
                headers = next(rows, ())
                texts.extend([sheet.title, str(headers)])
                sums = {}
                for i, row in enumerate(rows):
                    if i < 150:
                        texts.append(str(row))
                    for col, value in enumerate(row):
                        if type(value) in (int, float):
                            sums[col] = sums.get(col, 0) + value
                texts.append(str([(headers[c], v) for c, v in sums.items()]))
        finally:
            book.close()
    elif ext in (".png", ".jpeg", ".jpg", ".webp", ".bmp", ".gif"):
        with Image.open(path) as im:
            im.thumbnail((2048, 2048))
            with io.BytesIO() as buf:
                im.convert("RGB").save(buf, format="PNG")
                images.append(picture(buf.getvalue()))
    else:
        texts.append(path.read_text("utf-8"))
    return wrap_untrusted(ref.name, "\n".join(texts)), images


@dataclass
class Group:
    task: int
    start: float
    deadline: float
    active: int = 0
    timer: asyncio.TimerHandle | None = None


class Inbox:
    """prepare(env) may download attachments/expand forwards and returns the enriched envelope."""
    def __init__(self, db, cfg):
        self.db, self.cfg, self.groups = db, cfg, {}

    def _arm(self, key, group):
        if group.timer:
            group.timer.cancel()
        end = group.start+12 if group.active else min(group.start+12,group.deadline)
        group.timer = asyncio.get_running_loop().call_at(end, self._flush, key, group)

    def _flush(self, key, group):
        self.groups.pop(key)
        self.db.one("UPDATE tasks SET status='queued' WHERE id=? AND status='collecting'", (group.task,), write=True)
        self.db.changed()

    async def submit(self, env, prepare=None, *, forward_nodes=(), get_forward_msg=None):
        if not is_sender_allowed(self.cfg, env.channel, env.sender_id):
            return
        key = (env.channel, env.chat_key)
        loop = asyncio.get_running_loop()
        now = loop.time()
        group = self.groups.get(key)
        dt = datetime.fromtimestamp(env.created_at, ZoneInfo(self.cfg["app"]["timezone"]))
        with self.db.batch() as tx:
            if not tx.insert_message(env):
                return
            quick = try_handle_quick_command(tx, self.cfg, env.chat_key, env.raw_text, dt)
            if quick.handled:
                tx.enqueue_delivery("cmd:"+json.dumps([*key, env.msg_id]), env.chat_key, quick.reply_text)
                if quick.changed and not self.db.on_change:
                    loop.call_soon(refresh_views,self.db,self.cfg,dt)
                return quick
            if not group:
                ident = tx.create_task(env.chat_key, env.raw_text[:64] or "材料", "qa", now=env.created_at)
                tx.one("UPDATE tasks SET status='collecting',expires_at=? WHERE id=?", (int(time.time())+12,ident), write=True)
                group = self.groups[key] = Group(ident, now, now+3.5)
            args = (*key, env.msg_id)
            preparing = bool(prepare or forward_nodes or env.attachments)
            tx.one("UPDATE messages SET task_id=?,prepare_state=? WHERE channel=? AND chat_key=? AND msg_id=?",
                   (group.task,"pending" if preparing else "ready",*args), write=True)
        group.deadline = now+3.5
        if preparing:
            group.active += 1
        self._arm(key, group)
        if preparing:
            try:
                async with asyncio.timeout(45):
                    ready = await prepare(env) if prepare else env.model_copy(deep=True)
                    root = self.cfg["data_dir"]
                    for i, ref in enumerate(ready.attachments):
                        path = safe_data_path(root, ref.rel_path)
                        if not path.is_relative_to(root / "inbox"):
                            raise ValueError("入站附件必须位于 inbox")
                        async def chunks():
                            with path.open("rb") as stream:
                                while chunk := await asyncio.to_thread(stream.read, 65536):
                                    yield chunk
                        stored = await store_attachment(root,ref.name,chunks(),dt)
                        if ref.sha256 and ref.sha256 != stored.sha256:
                            raise ValueError("附件哈希不匹配")
                        ready.attachments[i] = stored.model_copy(update={"mime_type":ref.mime_type})
                    if forward_nodes:
                        material, anchor = await expand_forward(forward_nodes,get_forward_msg)
                        async def forwarded():
                            yield material.encode()
                        ready.attachments.append(await store_attachment(root,"转发.txt",forwarded(),dt))
                        ready.created_at = min(ready.created_at,anchor) if anchor is not None else ready.created_at
                self.db.one("""UPDATE messages SET raw_text=?,attachments_json=?,created_at=?,prepare_state='ready' WHERE
                    channel=? AND chat_key=? AND msg_id=?""", (ready.raw_text,json.dumps([a.model_dump() for a in
                    ready.attachments]),ready.created_at,*args), write=True)
            except BaseException:
                self.db.one("UPDATE messages SET prepare_state='failed' WHERE channel=? AND chat_key=? AND msg_id=?",
                            args, write=True)
                raise
            finally:
                group.active -= 1
                group.deadline = max(group.deadline,loop.time()+1.5)
                if self.groups.get(key) is group:
                    self._arm(key, group)
        return group.task
