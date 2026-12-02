import asyncio, base64, hashlib, io, json
import os, re, time
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import httpx

from .db import SQL
from .config import is_sender_allowed, safe_data_path, validate_external_url, wrap_untrusted
from .exporter import refresh_views
from .schemas import AttachmentRef
from .timeparse import try_handle_quick_command

@asynccontextmanager
async def public_stream(client, url):
    target = httpx.URL(url)
    ips = list(dict.fromkeys(await asyncio.to_thread(validate_external_url,str(target),addresses=True)))
    for ip in ips:
        req = client.build_request("GET",target.copy_with(host=ip),headers={"Host":target.netloc.decode(),
            "Accept-Encoding":"identity"},extensions={"sni_hostname":target.raw_host.decode()})
        try:
            response = await client.send(req,stream=True)
            break
        except (httpx.ConnectError,httpx.ConnectTimeout):
            if ip == ips[-1]:
                raise
    async with aclosing(response):
        yield response

async def fetch_article(url, transport=None):
    async with asyncio.timeout(15):
        for _ in range(6):
            async with httpx.AsyncClient(transport=transport,trust_env=False) as client:
                async with public_stream(client,url) as res:
                    if res.has_redirect_location:
                        url = urljoin(url,res.headers["location"])
                        continue
                    res.raise_for_status()
                    if res.headers.get("content-encoding", "identity") != "identity":
                        raise ValueError("网页返回不支持的压缩编码")
                    body = bytearray()
                    async for chunk in res.aiter_bytes(65536):
                        if len(body) + len(chunk) > 15_000_000:
                            raise ValueError("网页超过 15 MB")
                        body.extend(chunk)
                    import trafilatura
                    article = await asyncio.to_thread(trafilatura.extract, bytes(body))
                    return wrap_untrusted(url, article or "")
    raise ValueError("网页重定向超过五跳")

def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

@contextmanager
def attachment_scope(env,name):
    try:
        yield
    except Exception as exc:
        env.raw_text += "\n" + wrap_untrusted(name,f"【附件未读取: {type(exc).__name__}】")

async def file_chunks(path):
    with path.open("rb") as stream:
        while chunk := await asyncio.to_thread(stream.read,65536):
            yield chunk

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
            if not path.exists():
                os.replace(temp,path)
            elif file_hash(path) != sha:
                raise ValueError("收件缓存摘要冲突")
            else:
                os.utime(path,None)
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
            segments = [entry] if entry.get("type") == "forward" else node.get("content",node.get("message",[]))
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

IMAGE_LIMIT = 20
IMAGE_NOTICE = "图片过多已截取前 20 张"

def extract_attachment(root, ref, image_limit=IMAGE_LIMIT):
    path = safe_data_path(root, ref.rel_path)
    texts, images, ext = [], [], path.suffix.lower()
    if ext == ".zip":
        return extract_zip(path,ref.name,image_limit)
    if ext == ".pdf":
        import pymupdf
        with pymupdf.open(path) as pdf:
            for page in pdf:
                texts.append(text := page.get_text())
                if len(images) < 15 and len("".join(text.split())) < 30 and (page.get_image_info() or page.get_drawings()):
                    if len(images)>=image_limit:
                        if IMAGE_NOTICE not in texts:
                            texts.append(IMAGE_NOTICE)
                        continue
                    images.append(picture(page.get_pixmap(dpi=150).tobytes("png")))
    elif ext == ".docx":
        from docx import Document
        doc = Document(path)
        for p in doc.paragraphs:
            style = re.fullmatch(r"Heading ([1-9])", p.style.name)
            texts.append(("#"*int(style[1])+" " if style else "") + p.text)
        from .templates import template_paragraphs
        tokens = dict.fromkeys(token for paragraph in template_paragraphs(doc)
                               for token in re.findall(r"\{\{[^{}]+\}\}|【[^【】]+】",paragraph.text))
        texts.append("模板附件 "+ref.rel_path+"，表格坐标从 0 开始。占位符："+"、".join(tokens))
        for index,table in enumerate(doc.tables):
            texts.append(f"table={index}")
            for i, row in enumerate(table.rows):
                texts.extend(f"row={i} col={j} {cell.text}" for j,cell in enumerate(row.cells) if cell.text)
                texts.append("| " + " | ".join(c.text for c in row.cells) + " |")
                if i == 0:
                    texts.append("|" + "---|"*len(row.cells))
    elif ext == ".xlsx":
        from openpyxl import load_workbook
        texts.append("模板附件 "+ref.rel_path)
        book = load_workbook(path, data_only=False)
        try:
            for sheet in book:
                texts.append(f"{sheet.title} 合并区域 {sheet.merged_cells}")
                sums = {}
                for cell in sheet._cells.values():
                    value = cell.value
                    if value is not None and (cell.row<=151 or isinstance(value,str)):
                        texts.append(f"{cell.coordinate}={value}")
                    if cell.row>1 and type(value) in (int,float):
                        sums[cell.column] = sums.get(cell.column,0)+value
                texts.append(str([(sheet.cell(1,c).value,v) for c,v in sums.items()]))
        finally:
            book.close()
    elif ext in (".png", ".jpeg", ".jpg", ".webp", ".bmp", ".gif"):
        from PIL import Image
        if not image_limit:
            return wrap_untrusted(ref.name,IMAGE_NOTICE), []
        with Image.open(path) as im:
            if im.height > 2048 and im.height > 2.5*im.width:
                width = min(im.width,1600)
                scaled = im.resize((width,round(im.height*width/im.width)),Image.Resampling.LANCZOS) if width<im.width else im
                step = max(1680,(scaled.height-120+7)//8)
                slices = (scaled.crop((0,y,width,min(y+step+120,scaled.height)))
                          for y in range(0,max(1,scaled.height-120),step))
            else:
                im.thumbnail((2048,2048))
                slices = [im]
            for part in slices:
                if len(images)>=image_limit:
                    texts.append(IMAGE_NOTICE)
                    break
                with io.BytesIO() as buf:
                    part.convert("RGB").save(buf,format="PNG")
                    images.append(picture(buf.getvalue()))
    elif ext == ".pptx":
        from zipfile import ZipFile
        from xml.etree import ElementTree
        with ZipFile(path) as archive:
            slides = sorted((int(m[1]),p) for p in archive.namelist() if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml",p)))
            for _, slide in slides:
                texts.extend(t.text or "" for t in ElementTree.fromstring(archive.read(slide)).iter("{http://schemas.openxmlformats.org/drawingml/2006/main}t"))
    elif ext in (".txt",".md",".csv",".tsv",".json",".log",".xml",".html",".yaml",".yml"):
        raw = path.read_bytes()
        try:
            texts.append(raw.decode("utf-8-sig"))
        except UnicodeDecodeError:
            texts.append(raw.decode("gb18030",errors="replace"))
    else:
        texts.append("【无法解析此附件格式，请提供文本或现代 Office 文件】")
    return wrap_untrusted(ref.name, "\n".join(texts)), images

def extract_zip(path,name,image_limit):
    limit, used, count = 50*1024**2, 0, 0
    texts, images = [], []
    with ZipFile(path) as archive, TemporaryDirectory() as folder:
        for item in archive.infolist():
            label = item.filename
            if not item.flag_bits & 0x800 and label == item.orig_filename.replace(os.sep, "/"):
                raw_name = item.orig_filename.encode("cp437")
                for encoding in ("utf-8", "gb18030"):
                    try:
                        label = raw_name.decode(encoding)
                        break
                    except UnicodeDecodeError:
                        pass
            member = PureWindowsPath(label)
            if (label.endswith(("/", "\\")) or member.anchor or ".." in member.parts or ":" in label or "\0" in item.orig_filename
                    or "__MACOSX" in member.parts or member.name==".DS_Store" or member.suffix.lower()==".zip"):
                continue
            label = member.as_posix()
            if count >= 30 or item.file_size > limit-used:
                continue
            count += 1
            used += item.file_size
            target = Path(folder)/(str(count)+member.suffix.lower())
            try:
                target.write_bytes(archive.read(item))
                if member.suffix.lower() in (".docx",".xlsx",".pptx"):
                    with ZipFile(target) as office:
                        expanded = sum(entry.file_size for entry in office.infolist())
                    if expanded > limit-used:
                        continue
                    used += expanded
                part,pics = extract_attachment(folder,AttachmentRef(name=label,rel_path=target.name),image_limit-len(images))
                texts.append(part)
                images.extend(pics)
            except Exception as exc:
                texts.append(wrap_untrusted(label,f"【附件未读取: {type(exc).__name__}】"))
    return wrap_untrusted(name,"\n".join(texts)), images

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
        group.timer.cancel()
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
        group.active += int(preparing)
        self._arm(key, group)
        if preparing:
            try:
                async with asyncio.timeout(45):
                    ready = await prepare(env) if prepare else env.model_copy(deep=True)
                    root = self.cfg["data_dir"]
                    incoming, ready.attachments = ready.attachments, []
                    for ref in incoming:
                        with attachment_scope(ready,ref.name):
                            path = safe_data_path(root,ref.rel_path)
                            if not path.is_relative_to(root/"inbox"):
                                raise ValueError("入站附件必须位于 inbox")
                            stored = await store_attachment(root,ref.name,file_chunks(path),dt)
                            if ref.sha256 and ref.sha256 != stored.sha256:
                                raise ValueError("附件哈希不匹配")
                            ready.attachments.append(stored.model_copy(update={"mime_type":ref.mime_type}))
                    if forward_nodes:
                        material, anchor = await expand_forward(forward_nodes,get_forward_msg)
                        async def forwarded():
                            yield material.encode()
                        ready.attachments.append(await store_attachment(root,"转发.txt",forwarded(),dt))
                        ready.created_at = min(ready.created_at,anchor) if anchor is not None else ready.created_at
                self.db.one(SQL["prepare_message"], (ready.raw_text,json.dumps([a.model_dump() for a in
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
