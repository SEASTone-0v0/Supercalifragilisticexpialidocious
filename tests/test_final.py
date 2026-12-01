import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer
from datongling.config import validate_external_url
from datongling.engine import Engine
from datongling.exporter import refresh_views
from datongling.ingest import Inbox, extract_attachment, public_stream
from datongling.llm import Budget, Router
from datongling.renderers import markup
from datongling.scheduler import Scheduler, DeliveryRejected
from datongling.schemas import AttachmentRef, DocIR, ExtractionResult
from datongling.timeparse import parse_time, try_handle_quick_command
from datongling.web_local import create_app
from test_m1 import BASE, TZ
from test_m2 import app, completion, env

@pytest.mark.asyncio
async def test_provider_contract_and_repair(app,monkeypatch):
    db,cfg=app
    seen=[]
    def send(req):
        payload=json.loads(req.content)
        seen.append(payload)
        if len(seen)==1:
            return httpx.Response(400,json={"error":"unsupported response_format"})
        raw = '{"title":"旧稿","intent":"bad"}' if len(seen)==2 else '<think>{}</think>\n```json\n{"intent":"qa","title":"报告","extra":2}\n```'
        return httpx.Response(200,json={"choices":[{"message":{"content":raw}}]})
    monkeypatch.setenv("DEEPSEEK_API_KEY","fixture")
    reply=await Router(db,cfg,httpx.MockTransport(send)).call("fast_extract","测试",ExtractionResult)
    assert reply.value.title=="报告" and len(seen)==3
    assert seen[0]["messages"][1]["content"]=="测试" and seen[0]["max_tokens"]==8192
    assert seen[0]["response_format"]=={"type":"json_object"} and "response_format" not in seen[1]
    feedback=seen[-1]["messages"][-1]["content"]
    assert "旧稿" in feedback and "intent" in feedback

@pytest.mark.asyncio
async def test_image_quota_and_truncation(app,monkeypatch):
    db,cfg=app
    monkeypatch.setenv("OPENAI_API_KEY","fixture")
    seen=[]
    def send(req):
        p=json.loads(req.content)
        seen.append(p)
        return httpx.Response(200,json={"choices":[{"finish_reason":"length" if len(seen)==1 else "stop",
            "message":{"content":'{"title":"ok","intent":"qa"}'}}],"usage":{"total_tokens":200}})
    budget=Budget()
    await Router(db,cfg,httpx.MockTransport(send)).call("heavy_ace","图片",ExtractionResult,
        ["data:image/png;base64,"+"A"*2000000],budget)
    assert len(seen)==2 and "长度上限" in seen[1]["messages"][-1]["content"]
    assert seen[0]["max_completion_tokens"]==16384 and "response_format" not in seen[0]
    assert budget.remaining==47600 and db.one("SELECT max(reserved_tokens) FROM llm_usage")[0]<25000

@pytest.mark.parametrize("text,expected",[
    ("12月5日下午3点","2026-12-05 15:00"),("12月5日","2026-12-05 00:00"),("1月1号","2027-01-01 00:00"),
    ("今年1月2日","2026-01-02 00:00"),("明年1月2日","2027-01-02 00:00"),("周五下午","2026-12-04 15:00"),
    ("周三上午","2026-12-02 09:30"),("今晚","2026-12-02 20:00"),("明晚","2026-12-03 20:00"),
    ("今晚12点","2026-12-03 00:00"),("晚上十二点","2026-12-03 00:00")])
def test_time_rules(text,expected):
    assert parse_time(text,BASE,TZ).due.strftime("%Y-%m-%d %H:%M")==expected

def test_guarded_fallback(monkeypatch):
    import dateparser
    def forbidden(*args,**kwargs):
        pytest.fail("小数触发兜底")
    monkeypatch.setattr(dateparser,"parse",forbidden)
    assert not parse_time("12.5",BASE,TZ).due
    monkeypatch.setattr(dateparser,"parse",lambda *a,**kw: BASE.replace(year=2050))
    assert not parse_time("遥远的将来",BASE,TZ).due

def test_attachment_formats(app):
    _,cfg=app
    root=cfg["data_dir"]
    def extract(name):
        return extract_attachment(root,AttachmentRef(name=name,rel_path=name))[0]
    for name,encoding in [("a.txt","utf-8-sig"),("a.csv","gb18030")]:
        (root/name).write_bytes("账单".encode(encoding))
        assert "账单" in extract(name)
    (root/"a.doc").write_bytes(bytes([0,255]))
    assert "无法解析" in extract("a.doc")
    with ZipFile(root/"a.pptx","w") as archive:
        for i in [12,2]:
            archive.writestr(f"ppt/slides/slide{i}.xml",f'<a:t xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">页{i}</a:t>')
    assert "页2\n页12" in extract("a.pptx")

@pytest.mark.asyncio
async def test_isolation_and_failed_receipt(app,monkeypatch):
    db,cfg=app
    pool=Inbox(db,cfg)
    monkeypatch.setenv("DEEPSEEK_API_KEY","test")
    def send(req):
        prompt=json.loads(req.content)["messages"][1]["content"]
        assert "链接未抓取" in prompt and "附件未读取" in prompt and "有效材料" in prompt
        return completion(dict(intent="qa",title="已读"))
    for name,raw in [("bad.docx",b"junk"),("good.csv","有效材料".encode("gb18030"))]:
        (cfg["data_dir"]/"inbox"/name).write_bytes(raw)
    await pool.submit(env(1,"整理 http://127.0.0.1/",attachments=[
        AttachmentRef(name=n,rel_path="inbox/"+n) for n in ["bad.docx","good.csv","missing.txt"]]))
    pool._flush(("qq","a"),pool.groups["qq","a"])
    await Engine(db,cfg,Router(db,cfg,httpx.MockTransport(send))).run_once()
    assert db.one("SELECT status FROM tasks")[0]=="done"
    for provider in cfg["providers"].values():
        if "api_key_env" in provider:
            monkeypatch.delenv(provider["api_key_env"], raising=False)
    ident=db.create_task("a","无法处理","qa")
    await Engine(db,cfg).run_once(ident)
    assert db.one("SELECT status FROM tasks WHERE id=?",(ident,))[0]=="failed"
    row=db.one("SELECT e.markdown_line,d.text_body FROM events e JOIN deliveries d USING(dedupe_key) WHERE kind='error'")
    assert row[0]==row[1] and "T002" in row[0]

@pytest.mark.asyncio
async def test_waiting_parent_and_model_number(app,monkeypatch):
    db,cfg=app
    monkeypatch.setenv("DEEPSEEK_API_KEY","test")
    ident=db.create_task("a","原来的问题","qa")
    db.one("UPDATE tasks SET status='waiting_user',expires_at=2000000000 WHERE id=?",(ident,),write=True)
    ref=AttachmentRef(name="附件",rel_path="inbox/original.txt")
    (cfg["data_dir"]/ref.rel_path).write_text("原始附件内容","utf-8")
    db.insert_message(env("original","原来的问题",attachments=[ref]))
    db.one("UPDATE messages SET task_id=? WHERE msg_id='original'",(ident,),write=True)
    prompts=[]
    def send(req):
        prompts.append(json.loads(req.content)["messages"][1]["content"])
        return completion(dict(title="解答",intent="qa"))
    engine=Engine(db,cfg,Router(db,cfg,httpx.MockTransport(send)),clock=lambda:1800000000)
    await engine.run_once(db.create_task("a","补充说明","qa"))
    assert all(t in prompts[0] for t in ["原来的问题","补充说明","原始附件内容"])
    assert db.one("SELECT count(*) FROM tasks")[0]==1
    for text in ["对比T1型号","T999 无关","t1 无关"]:
        await engine.run_once(db.create_task("a",text,"qa"))
        assert "已锁定父任务" not in prompts[-1]
    assert not try_handle_quick_command(db,cfg,"a","#3 材料编号",BASE).handled

@pytest.mark.asyncio
async def test_pending_and_dismiss(app):
    db,cfg=app
    i=db.create_todo("a","核对账单",int(BASE.timestamp()))
    db.one("UPDATE todos SET status='pending_confirmation' WHERE id=?",(i,),write=True)
    assert "[待确认时间]" in try_handle_quick_command(db,cfg,"a","待办",BASE).reply_text
    Scheduler(db,cfg,{}).digest(db,"morning",BASE)
    assert "[待确认时间]" in db.one("SELECT text_body FROM deliveries")[0]
    db.enqueue_delivery("unknown","qq:private:1","失败")
    db.one("UPDATE deliveries SET status='unknown' WHERE dedupe_key='unknown'",write=True)
    async with TestClient(TestServer(create_app(Inbox(db,cfg)))) as client:
        path="/api/deliveries/unknown/dismiss"
        assert (await client.post(path)).status==200 and (await client.post(path)).status==409
        state=await (await client.get("/api/state")).json()
        assert not state["deliveries"] and state["todos"][0]["status"]=="pending_confirmation"

@pytest.mark.asyncio
async def test_multi_ip_and_nat64(monkeypatch):
    with pytest.raises(ValueError):
        validate_external_url("https://[64:ff9b::7f00:1]")
    monkeypatch.setattr("datongling.ingest.validate_external_url",lambda *a,**kw:["2001:db8::42","8.8.8.8"])
    def send(req):
        if req.url.host=="2001:db8::42":
            raise httpx.ConnectError("无路由")
        assert req.headers["host"]=="example.com" and req.extensions["sni_hostname"]=="example.com"
        return httpx.Response(200,content=b"ok")
    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        async with public_stream(client,"https://example.com") as res:
            assert await res.aread()==b"ok"

def test_markdown_and_incremental_journal(app):
    db,cfg=app
    title="增长 15% (2026-12-02)"
    ir=DocIR(title=title,blocks=[dict(kind="paragraph",text=title,bold=True)])
    assert "**"+title+"**" in markup(ir,"md")
    db.create_task("a",title,"qa",now=BASE.timestamp())
    later=BASE.replace(day=4)
    refresh_views(db,cfg,later)
    journal=cfg["data_dir"]/"journals"/"2026-12-02.md"
    assert title in journal.read_text("utf-8")
    os.utime(journal,(100,100))
    refresh_views(db,cfg,later)
    assert journal.stat().st_mtime==100
    refresh_views(db,cfg,later,rebuild=True)
    assert journal.stat().st_mtime>100

def test_wheel_external_directory(tmp_path):
    root=Path(__file__).resolve().parents[1]
    assert (root/"config.example.toml").read_bytes()==(root/"datongling/assets/config.example.toml").read_bytes()
    packages=tmp_path/"packages"
    run=tmp_path/"empty"
    run.mkdir()
    env={k:v for k,v in os.environ.items() if k not in {"PYTHONPATH","DATONGLING_HOME","DATONGLING_DATA_DIR"}}
    env.update(WEB_TOKEN="",CALENDAR_TOKEN="")
    def command(args):
        subprocess.run(args,cwd=run,env=env,check=True,capture_output=True,timeout=100)
    command(["uv","build","--wheel","--out-dir",str(packages),str(root)])
    wheel,=packages.glob("*.whl")
    interpreter=tmp_path/"runtime"/("Scripts/python.exe" if os.name=="nt" else "bin/python")
    command(["uv","venv","--python",sys.executable,str(tmp_path/"runtime")])
    command(["uv","pip","install","--python",str(interpreter),str(wheel)])
    command([str(interpreter),"-I","-m","datongling","check"])
    command([str(interpreter),"-I","-m","datongling","rebuild"])
    assert (run/"data"/"看板.html").is_file()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    (run/"config.toml").write_text((root/"config.example.toml").read_text("utf-8").replace("18765",str(port)),"utf-8")
    cli=[str(interpreter),"-I","-m","datongling","bg"]
    try:
        command(cli+["start"])
        with httpx.Client(trust_env=False) as client:
            assert client.get(f"http://127.0.0.1:{port}/api/state").json()["tasks"]==[]
    finally:
        command(cli+["stop"])
    assert not (run/"data"/"run.control").exists()

@pytest.mark.asyncio
async def test_onebot_refusal_and_group_filter(app):
    from datongling.adapters import OneBot
    db,cfg=app
    cfg["whitelist"]["qq_groups"]=["10"]
    bot=OneBot(Inbox(db,cfg))
    await bot.receive(dict(user_id="1",group_id=8,message="/dt 待办"))
    assert not db.rows("SELECT id FROM messages")
    class WS:
        async def send(self,data):
            bot.pending[json.loads(data)["echo"]].set_result({"retcode":1404})
    bot.ws=WS()
    with pytest.raises(DeliveryRejected):
        await bot.api("send_private_msg",message="测试")
    db.enqueue_delivery("msg","qq:private:1","消息")
    await Scheduler(db,cfg,{"qq":bot}).deliver()
    assert db.one("SELECT status FROM deliveries")[0]=="pending"

@pytest.mark.asyncio
@pytest.mark.parametrize("loop",["run","outbox"])
async def test_guarded_iteration(app,monkeypatch,loop):
    db,cfg=app
    sched=Scheduler(db,cfg,{})
    ticks=[]
    def tick():
        ticks.append(True)
        if len(ticks)==1:
            raise OSError("瞬态错误")
        raise asyncio.CancelledError()
    delays=[]
    async def sleep(seconds):
        delays.append(seconds)
    monkeypatch.setattr(sched,"tick",tick)
    monkeypatch.setattr(asyncio,"sleep",sleep)
    with pytest.raises(asyncio.CancelledError):
        await getattr(sched,loop)()
    assert len(ticks)==2 and delays==[2]

def test_document_styles_and_wide_pdf(app,tmp_path):
    import pymupdf
    from docx import Document
    from docx.oxml.ns import qn
    from openpyxl import load_workbook
    from datongling.renderers import pdf_file, docx_file, xlsx_file
    from test_m2 import sheet
    _,cfg=app
    ir=DocIR(title="标题",blocks=[dict(kind="heading",level=2,text="细节"),dict(kind="callout",text="提示"),
                                 dict(kind="table",headers=[f"列{i}" for i in range(80)],rows=[["数据"]*80])])
    pdf_file(tmp_path/"file.pdf",ir,cfg)
    with pymupdf.open(tmp_path/"file.pdf") as pdf:
        assert pdf[0].rect.width>pdf[0].rect.height and [2,"细节",1] in pdf.get_toc()
    docx_file(tmp_path/"file.docx",ir,cfg)
    doc=Document(tmp_path/"file.docx")
    table=doc.tables[0]
    assert table.style.name=="Table Grid" and table.cell(0,0).paragraphs[0].runs[0].bold
    assert table._tbl.findall(".//"+qn("w:cantSplit")) and doc._element.findall(".//"+qn("w:left"))
    xlsx_file(tmp_path/"file.xlsx",sheet(rows=[["预算",1234567890.12]]))
    book=load_workbook(tmp_path/"file.xlsx")
    try:
        assert book.active["A3"].value=="合计" and book.active["B3"].font.bold
        assert book.active.column_dimensions["B"].width>=len("1,234,567,890.12")+4
    finally:
        book.close()

@pytest.mark.asyncio
async def test_reasoner_options(app,monkeypatch):
    db,cfg=app
    monkeypatch.setenv("DEEPSEEK_API_KEY","fixture")
    cfg["routes"]["heavy_ace"]=["deepseek/deepseek-reasoner"]
    def handle(req):
        payload=json.loads(req.content)
        assert "temperature" not in payload and "response_format" not in payload
        assert payload["max_tokens"]==16384 and isinstance(payload["messages"][1]["content"],str)
        return completion(dict(title="完成",intent="qa"))
    response=await Router(db,cfg,httpx.MockTransport(handle)).call("heavy_ace","核对",ExtractionResult)
    assert response.value.title=="完成"
