from datetime import datetime
from email.message import Message

import httpx
from aibot import decrypt_file

from ..config import signed_path
from ..ingest import public_stream, store_attachment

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

def text_chunks(text, limit):
    data = text.encode("utf8")
    start = 0
    while start + limit < len(data):
        end = start + limit
        newline = data.rfind(b"\n", start, end)
        if newline >= start:
            end = newline + 1
        else:
            while data[end] & 0xC0 == 0x80:
                end -= 1
        yield data[start:end].decode("utf8")
        start = end
    yield data[start:].decode("utf8")
