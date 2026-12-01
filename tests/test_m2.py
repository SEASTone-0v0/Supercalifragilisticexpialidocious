import asyncio
import hashlib
import json
import socket
from datetime import date, datetime
from base64 import b64decode
from io import BytesIO

import pymupdf as fitz
import httpx
import pytest
from docx import Document
from docx.oxml.ns import qn
from fontTools.ttLib import TTFont
from lxml import html
from openpyxl import load_workbook
from PIL import Image

from datongling.config import load_config
from datongling.db import Database
from datongling.engine import Engine
from datongling.ingest import Inbox, expand_forward, extract_attachment, fetch_article, store_attachment
from datongling.llm import Router
from datongling.renderers import FONT, stage
from datongling.schemas import AttachmentRef, ExtractionResult, InboundEnvelope, SheetIR


@pytest.fixture
def app(tmp_path):
    cfg = load_config(tmp_path)
    for name, chain in cfg["routes"].items():
        cfg["routes"][name] = [r for r in chain if "cli" not in cfg["providers"][r.split("/", 1)[0]]]
    cfg["whitelist"]["qq_users"] = ["1"]
    cfg["render"] = {"font_path": str(FONT)}
    return Database(cfg["data_dir"]/"assistant.db"), cfg


def env(i, text="", ts=1796083200, **kw):
    return InboundEnvelope(channel="qq",chat_key="a",sender_id="1",msg_id=str(i),created_at=ts,raw_text=text,**kw)


def sheet(formats=("xlsx",), rows=None):
    return SheetIR(title="预算表",formats=list(formats),tabs=[dict(name="支出",
        columns=[dict(name="预算项目"),dict(name="金额",type="money")],
        rows=rows or [["差旅",1000]],sum_columns=["金额"])])


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.asyncio
async def test_sliding_pool_and_command(app):
    db,cfg = app
    pool = Inbox(db,cfg)
    db.create_todo("a","核对",1796083200)
    ident = await pool.submit(env(1,"整理"))
    await asyncio.sleep(.15)
    with fitz.open() as pdf:
        pdf.new_page()
        pdf.save(cfg["data_dir"]/"inbox/q.pdf")
    assert await pool.submit(env(2,attachments=[AttachmentRef(name="报价.pdf",rel_path="inbox/q.pdf")])) == ident
    assert await pool.submit(env(3,"导个表")) == ident
    assert await pool.submit(env(3,"导个表")) is None
    quick = await asyncio.wait_for(pool.submit(env(4,"#1 ok")), .25)
    assert quick.changed and db.get_todo("a",1)["status"] == "done"
    assert db.claim_task() is None
    await asyncio.sleep(3.3)
    assert not db.claim_task()
    await asyncio.sleep(.3)
    assert db.claim_task()["id"] == ident
    assert db.one("SELECT count(*) FROM tasks")[0] == 1
    assert db.one("SELECT count(*) FROM messages WHERE task_id=?",(ident,))[0] == 3


@pytest.mark.asyncio
async def test_pdf_route_and_storage(app,monkeypatch):
    db,cfg = app
    with fitz.open() as pdf:
        pdf.new_page().insert_text((20,40),"Ordinary text " * 5)
        page = pdf.new_page(width=144,height=72)
        page.draw_rect((5,5,100,50))
        data = pdf.tobytes()
    async def chunks():
        yield data[:23]
        yield data[23:]
    ref = await store_attachment(cfg["data_dir"],"slides.pdf",chunks(),datetime(2026,12,1))
    assert ref.rel_path == f"inbox/202612/{hashlib.sha256(data).hexdigest()[:32]}.pdf"
    text, images = extract_attachment(cfg["data_dir"],ref)
    assert "Ordinary text" in text and text.startswith("<untrusted_material")
    with Image.open(BytesIO(b64decode(images[0].split(",")[1]))) as scan:
        assert scan.size == (300,150)
        assert scan.info["dpi"] == pytest.approx((150,150),abs=.02)
    pool=Inbox(db,cfg)
    await pool.submit(env(1,"读材料",attachments=[ref]))
    pool.groups[("qq","a")].timer.cancel()
    pool._flush(("qq","a"),pool.groups[("qq","a")])
    def respond(req):
        payload=json.loads(req.content)
        assert payload["model"] == cfg["routes"]["multimodal_long"][0].split("/")[1]
        assert payload["messages"][1]["content"][1]["image_url"]["url"] == images[0]
        return completion(dict(title="材料",intent="qa"))
    monkeypatch.setenv("GEMINI_API_KEY","test")
    await Engine(db,cfg,Router(db,cfg,httpx.MockTransport(respond))).run_once()


@pytest.mark.asyncio
async def test_safe_fetch(app,monkeypatch):
    answered, calls = [], []
    def lookup(host,*args,**kwargs):
        answered.append(host)
        ip = "1.1.1.1" if len(answered)==1 else "127.0.0.1"
        return [(socket.AF_INET,socket.SOCK_STREAM,6,"",(ip,443))]
    monkeypatch.setattr(socket,"getaddrinfo",lookup)
    def redirect(req):
        calls.append(req)
        assert req.url.host == "1.1.1.1" and req.headers["host"] == "public.example"
        assert req.extensions["sni_hostname"] == "public.example"
        return httpx.Response(302,headers={"location":"/next"})
    with pytest.raises(ValueError, match="非公网"):
        await fetch_article("https://public.example/",httpx.MockTransport(redirect))
    assert len(calls)==1 and len(answered)==2
    for target in ("http://127.0.0.1/","http://10.0.0.1/","http://[::1]/"):
        answered.clear()
        with pytest.raises(ValueError,match="非公网"):
            await fetch_article("https://public.example/",httpx.MockTransport(
                lambda req: httpx.Response(302,headers={"Location":target})))
    with pytest.raises(ValueError,match="沙箱"):
        extract_attachment(app[1]["data_dir"],AttachmentRef(name="x",rel_path="../outside.txt"))


def completion(value,tokens=125):
    return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(value,ensure_ascii=False)}}],
                                    "usage":{"total_tokens":tokens}})


@pytest.mark.asyncio
async def test_router_repair_fallback_and_budget(app,monkeypatch):
    db,cfg=app
    for p in cfg["providers"].values():
        if "api_key_env" in p:
            monkeypatch.setenv(p["api_key_env"],"test")
    cfg["budget"]["gpt_daily_max_calls"]=1
    calls=[]
    def answer(req):
        p=json.loads(req.content)
        calls.append(p)
        model=p["model"]
        if len(calls)==1:
            return completion({"bad":True})
        return completion(dict(intent="qa",title="完成"))
    router=Router(db,cfg,httpx.MockTransport(answer))
    reply=await router.call("heavy_ace","!gpt",ExtractionResult)
    assert reply.model=="deepseek-reasoner" and reply.gpt_downgraded
    assert reply.note == "（注：今日 GPT 配额已满，本轮由 DeepSeek 深度推理完成）"
    assert db.one("SELECT actual_tokens,status FROM llm_usage")[:] == (125,"ok")
    calls.clear()
    def failover(req):
        p=json.loads(req.content)
        calls.append(p)
        if len(calls)<=2:
            return completion({"bad":True})
        if len(calls)==3:
            return httpx.Response(429)
        return completion(dict(intent="qa",title="完成"))
    reply=await Router(db,cfg,httpx.MockTransport(failover)).call("fast_extract","整理",ExtractionResult)
    assert reply.provider=="gemini" and len(calls)==4
    assert calls[0]["model"]==calls[1]["model"] and len(calls[1]["messages"])==3


def test_real_formats_immutable(app):
    _,cfg=app
    root=cfg["data_dir"]
    ir=sheet(["xlsx","pdf","docx","md","html"], [["预算项目<script>alert(1)</script>",1234.5]]*120)
    with stage(cfg,ir,18,1,date(2026,12,1)) as (files,publish):
        publish()
    paths={a["fmt"]:root/a["rel_path"] for a in files}
    assert all(digest(root/a["rel_path"])==a["sha256"] for a in files)
    doc=Document(paths["docx"])
    assert doc.tables[0].rows[0]._tr.xpath("./w:trPr/w:tblHeader")
    assert all(r.get(qn("w:eastAsia")) for r in doc.element.xpath("//w:r/w:rPr/w:rFonts"))
    x=load_workbook(paths["xlsx"])
    ws=x.active
    assert ws.freeze_panes=="A2" and ws.auto_filter.ref=="A1:B121"
    assert ws["B122"].value=="=SUM(B2:B121)" and ws["B2"].number_format=="#,##0.00"
    width=max(len(str(r[0]).encode("gbk")) for r in ir.tabs[0].rows)
    assert ws.column_dimensions["A"].width==min(55,max(8,width*1.25+4))
    x.close()
    with fitz.open(paths["pdf"]) as pdf:
        assert len(pdf)>1 and pdf.get_toc()
        for i,p in enumerate(pdf):
            text=p.get_text()
            assert "金额" in text and f"第 {i+1} / {len(pdf)} 页" in text and "�" not in text
    dom=html.fromstring(paths["html"].read_bytes().decode("utf-8"))
    assert not dom.xpath("//script|//*[@href or @src]") and "@media print" in dom.xpath("//style")[0].text
    assert "预算项目<script>" in dom.text_content() and "|:---|" in paths["md"].read_text("utf-8")
    with pytest.raises(FileExistsError), stage(cfg,ir,18,1,date.today()) as (_,publish):
        publish()
    assert not list((root/"artifacts").glob(".tmp_*"))
    with TTFont(FONT) as font:
        chars={ord(c) for a in range(0xb0,0xf8) for b in range(0xa1,0xff)
               for c in bytes([a,b]).decode("gb2312","ignore")}
        assert chars <= font.getBestCmap().keys() and FONT.stat().st_size<=2_200_000


@pytest.mark.asyncio
async def test_cross_day(app,monkeypatch):
    db,cfg=app
    now=[1796083200]
    root=cfg["data_dir"]
    for p in cfg["providers"].values():
        if "api_key_env" in p:
            monkeypatch.setenv(p["api_key_env"],"test")
    prompts=[]
    def respond(req):
        payload=json.loads(req.content)
        prompt=payload["messages"][1]["content"]
        prompts.append(prompt)
        if len(prompts)==1:
            prior=sheet().model_dump()
            prior["tabs"][0]["columns"].append(dict(name="税率",type="number"))
            prior["tabs"][0]["rows"][0].append(.06)
            return completion(dict(intent="doc",title="预算表",deliverable={"blueprint":prior},
                                   todos=[dict(title="提交",raw_time_expr="明天下午三点")]))
        if len(prompts)==2:
            assert "预算表" in prompt and "历史任务目录" in prompt
            return completion(dict(intent="followup",title="预算表",inherit_task_id=1))
        hist=prompt.split("上版资料：\n")[1].split("\n返回完整新版")[0]
        assert len(hist.encode())<=2000 and "机密原始消息" not in prompt
        capsule,previous=map(json.loads,hist.split("\n"))
        assert capsule["goal"]=="预算表"
        tab=previous["tabs"][0]
        tab["columns"].append(dict(name="税额",type="money"))
        for row in tab["rows"]:
            row[1]=round(row[1]*.85,2)
            row.append(round(row[1]*row[2],2))
        previous["formats"]=["pdf"]
        return completion(dict(blueprint=previous))
    engine=Engine(db,cfg,Router(db,cfg,httpx.MockTransport(respond)),clock=lambda:now[0])
    pool=Inbox(db,cfg)
    async def send(i,text):
        await pool.submit(env(i,text,now[0]))
        group=pool.groups["qq","a"]
        group.timer.cancel()
        pool._flush(("qq","a"),group)
        await engine.run_once()
    await send(1,"机密原始消息：差旅 1000，适用税率 6%，预算表")
    first=next((root/"artifacts/T001/v1").glob("*.xlsx"))
    sha=digest(first)
    now[0]+=86400
    await send(2,"把昨天预算表差旅下调 15%，加一列税额并导个 PDF")
    assert len(prompts)==3 and digest(first)==sha
    revised=root/"artifacts/T001/v2"
    book=load_workbook(next(revised.glob("*.xlsx")))
    assert list(book.active.values)[1]==("差旅",850,.06,51)
    book.close()
    with fitz.open(next(revised.glob("*.pdf"))) as pdf:
        assert "850" in pdf[0].get_text() and "税额" in pdf[0].get_text()
    assert db.one("SELECT count(*) FROM task_revisions WHERE task_id=1")[0]==2
    assert len(db.rows("SELECT * FROM deliveries WHERE status='pending' AND task_id=1"))==2
    assert db.one("SELECT count(*) FROM events WHERE task_id=1")[0]==2
    assert "v2" in (root/"board-data.js").read_text("utf-8")
    assert "v2" in sorted((root/"journals").glob("*.md"))[-1].read_text("utf-8")
    assert "BEGIN:VTODO" in (root/"calendar.ics").read_text("utf-8")


@pytest.mark.asyncio
async def test_forward_limits():
    fetched=[]
    async def fetch(ident):
        fetched.append(ident)
        return {"messages":nodes(int(ident))}
    def nodes(i):
        return [{"time":100-i,"sender":{"nickname":"甲"},"content":[
            {"type":"text","data":{"text":"<发言>"}},{"type":"forward","data":{"id":str(i+1)}}]}]
    text,anchor=await expand_forward(nodes(0)*205,fetch)
    assert len(fetched)==3 and text.count("【转发·")==200 and anchor==97
    assert "&lt;发言&gt;" in text



@pytest.mark.asyncio
@pytest.mark.parametrize("fail_after_move",[False,True])
async def test_publish_recovers_without_second_model_call(app,monkeypatch,fail_after_move):
    from datongling.renderers import Publication
    db,cfg=app
    monkeypatch.setenv("DEEPSEEK_API_KEY","test")
    calls=[]
    def writer(req):
        calls.append(req)
        return completion(dict(intent="doc",title="预算",deliverable={"blueprint":sheet().model_dump()}))
    engine=Engine(db,cfg,Router(db,cfg,httpx.MockTransport(writer)))
    ident=db.create_task("a","预算","doc")
    original=Publication.__call__
    def interrupt(pub):
        if fail_after_move:
            original(pub)
        raise OSError("模拟发布中断")
    with monkeypatch.context() as mp:
        mp.setattr(Publication,"__call__",interrupt)
        with pytest.raises(ExceptionGroup):
            await engine.run_once()
    assert db.claim_delivery() is None
    await engine.run_once()
    assert len(calls)==1 and db.claim_delivery()["task_id"]==ident
    assert db.one("SELECT status FROM tasks")[0]=="done"
    art=json.loads(db.one("SELECT artifacts_json FROM task_revisions")[0])[0]
    assert digest(cfg["data_dir"]/art["rel_path"])==art["sha256"]
    assert art["name"] in (cfg["data_dir"]/"board-data.js").read_text("utf-8")


@pytest.mark.asyncio
async def test_bounded_tools_expire(app,monkeypatch):
    db,cfg=app
    monkeypatch.setenv("DEEPSEEK_API_KEY","test")
    monkeypatch.setenv("KIMI_API_KEY","test")
    count=0
    def respond(req):
        nonlocal count
        count+=1
        if count==1:
            return completion(dict(intent="multi_step",title="对比预算"))
        return completion(dict(tool="search_history_tasks",query="预算"))
    now=[1796083200]
    engine=Engine(db,cfg,Router(db,cfg,httpx.MockTransport(respond)),clock=lambda:now[0])
    db.create_task("a","对比预算","multi_step",now=now[0])
    await engine.run_once()
    assert count==9
    row=db.one("SELECT * FROM tasks")
    assert row["status"]=="waiting_user" and row["expires_at"]==now[0]+72*3600
    assert "八步上限" in db.one("SELECT text_body FROM deliveries")[0]
    now[0]+=72*3600
    await engine.run_once()
    assert db.one("SELECT status FROM tasks")[0]=="cancelled"
    assert "cancelled" in (cfg["data_dir"]/"board-data.js").read_text("utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode",["reply","explicit","hot"])
async def test_parent_resolution(app,monkeypatch,mode):
    db,cfg=app
    for provider in cfg["providers"].values():
        if "api_key_env" in provider:
            monkeypatch.setenv(provider["api_key_env"],"test")
    now=[1796083200]
    phase=0
    def respond(req):
        nonlocal phase
        phase+=1
        prompt=json.loads(req.content)["messages"][1]["content"]
        if phase in (1,2):
            return completion(dict(intent="doc",title=("预算" if phase==1 else "会议"),
                                   deliverable={"blueprint":sheet().model_dump()}))
        if phase==3:
            assert "上版资料" not in prompt and "已锁定父任务" in prompt
            return completion(dict(intent="followup",title="调整"))
        assert "上版资料" in prompt
        wanted="会议" if mode=="hot" else "预算"
        assert json.loads(prompt.split("上版资料：\n")[1].splitlines()[0])["goal"]==wanted
        return completion(dict(blueprint=sheet().model_dump()))
    engine=Engine(db,cfg,Router(db,cfg,httpx.MockTransport(respond)),clock=lambda:now[0])
    db.create_task("a","预算","doc",now=now[0])
    await engine.run_once()
    db.record_reply(1,"receipt1")
    now[0]+=15
    db.create_task("a","会议","doc",now=now[0])
    await engine.run_once()
    if mode!="hot":
        now[0]+=86400
    pool=Inbox(db,cfg)
    await pool.submit(env(22,"#T1 加一列" if mode=="explicit" else "加一列",now[0],
                          reply_to_msg_id="receipt1" if mode=="reply" else None))
    group=pool.groups["qq","a"]
    group.timer.cancel()
    pool._flush(("qq","a"),group)
    await engine.run_once()
    assert phase==4
    assert db.one("SELECT id FROM tasks WHERE latest_ver=2")[0]==(2 if mode=="hot" else 1)


@pytest.mark.asyncio
async def test_forward_time_and_office_ingest(app):
    db,cfg=app
    root=cfg["data_dir"]
    inbox=Inbox(db,cfg)
    async def fetch(msg_id):
        assert msg_id=="88"
        return {"data":{"messages":[{"sender":{"nickname":"甲"},"time":1796000000,"content":"明天下午开会"}]}}
    await inbox.submit(env(1,"整理转发"),forward_nodes=[{"type":"forward","data":{"id":"88"}}],get_forward_msg=fetch)
    inbox.groups["qq","a"].timer.cancel()
    m=db.one("SELECT * FROM messages")
    ref=AttachmentRef(**json.loads(m["attachments_json"])[0])
    assert m["created_at"]==1796000000
    assert "【转发·甲·1796000000】明天下午开会" in extract_attachment(root,ref)[0]
    for fmt in ("docx","xlsx"):
        with stage(cfg,sheet([fmt]),18,{"docx":1,"xlsx":2}[fmt],date.today()) as (files,publish):
            publish()
        art=files[0]
        text,images=extract_attachment(root,AttachmentRef(name=art["name"],rel_path=art["rel_path"]))
        assert "预算项目" in text and "差旅" in text and "1000" in text and not images
    Image.new("RGB",(3200,1600)).save(root/"inbox/截图.png")
    _,images=extract_attachment(root,AttachmentRef(name="截图.png",rel_path="inbox/截图.png"))
    assert Image.open(BytesIO(b64decode(images[0].split(",")[1]))).size==(2048,1024)


@pytest.mark.asyncio
async def test_router_hard_timeout_missing_key_and_loop_budget(app,monkeypatch):
    from datongling.llm import Budget, BudgetExceeded
    db,cfg=app
    cfg["timeouts"]["request_seconds"]=.03
    monkeypatch.delenv("DEEPSEEK_API_KEY",raising=False)
    for key in ("KIMI_API_KEY","GEMINI_API_KEY"):
        monkeypatch.setenv(key,"test")
    calls=[]
    async def stalled(req):
        calls.append(json.loads(req.content)["model"])
        if len(calls)==1:
            await asyncio.sleep(10)
        return completion(dict(title="答复",intent="qa"))
    router=Router(db,cfg,httpx.MockTransport(stalled))
    async with asyncio.timeout(1):
        reply=await router.call("fast_extract","问",ExtractionResult)
    assert len(calls)==2 and reply.provider=="gemini"
    with pytest.raises(BudgetExceeded):
        await router.call("doc_writer","甲"*49000,ExtractionResult,budget=Budget())
    assert len(calls)==2


@pytest.mark.asyncio
async def test_late_download_keeps_same_queued_task(app):
    db,cfg=app
    pool=Inbox(db,cfg)
    started,release=asyncio.Event(),asyncio.Event()
    async def download(e):
        started.set()
        await release.wait()
        return e
    job=asyncio.create_task(pool.submit(env(1,"下载材料"),download))
    await started.wait()
    group=pool.groups["qq","a"]
    assert group.timer.when()==pytest.approx(group.start+12,abs=.001,rel=0)
    assert db.one("SELECT prepare_state FROM messages")[0]=="pending"
    group.timer.cancel()
    pool._flush(("qq","a"),group)
    assert db.claim_task()["id"]==group.task
    release.set()
    assert await job==group.task
    assert db.one("SELECT prepare_state,task_id FROM messages")[:]==("ready",group.task)


@pytest.mark.asyncio
async def test_finishing_download_extends_window(app):
    db,cfg=app
    pool=Inbox(db,cfg)
    async def finish(e):
        group=pool.groups["qq","a"]
        group.deadline=asyncio.get_running_loop().time()-.1
        return e
    await pool.submit(env(1,"材料"),finish)
    group=pool.groups["qq","a"]
    assert 1.4 < group.timer.when()-asyncio.get_running_loop().time() <= 1.5
    group.timer.cancel()


def test_scan_limit(app):
    _,cfg=app
    root=cfg["data_dir"]
    path=root/"inbox/扫描.pdf"
    with fitz.open() as pdf:
        for _ in range(18):
            pdf.new_page(width=72,height=72).draw_rect((1,1,58,48))
        pdf.save(path)
    _,images=extract_attachment(root,AttachmentRef(name=path.name,rel_path="inbox/扫描.pdf"))
    assert len(images)==15
