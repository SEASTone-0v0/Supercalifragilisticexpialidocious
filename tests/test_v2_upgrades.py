import base64
import io
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer
from docx import Document
from docx.oxml.ns import qn
from icalendar import Calendar
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from PIL import Image, ImageDraw
from pptx import Presentation

from datongling.adapters import WeCom, preview_link
from datongling.config import load_config, signed_path
from datongling.db import Database
from datongling.engine import Engine
from datongling.exporter import refresh_views
from datongling.ingest import Inbox, extract_attachment
from datongling.renderers import stage
from datongling.scheduler import Scheduler
from datongling.schemas import AttachmentRef, DeliverableSpec, ExtractionResult, InboundEnvelope, SheetIR
from datongling.timeparse import parse_time, try_handle_quick_command
from datongling.web_local import create_app

BASE = datetime(2026,12,2,12,tzinfo=ZoneInfo("Asia/Shanghai"))

@pytest.fixture
def app(tmp_path):
    cfg = load_config(tmp_path)
    return Database(cfg["data_dir"]/"assistant.db"), cfg

def attachment(name):
    return AttachmentRef(name=name,rel_path="inbox/"+name)

@pytest.mark.parametrize("height",[8000,18000])
def test_screenshot(tmp_path,height):
    image = Image.new("RGB",(1080,height),"white")
    pen = ImageDraw.Draw(image)
    for pos in range(0,height,40):
        pen.text((3,pos),str(pos),fill="black")
    image.putpixel((1079,height-1),(255,0,0))
    image.save(tmp_path/"s.png")
    _,raw = extract_attachment(tmp_path,AttachmentRef(name="截图",rel_path="s.png"))
    slices = [Image.open(io.BytesIO(base64.b64decode(s.split(",")[1]))) for s in raw]
    assert 1<len(slices)<=8 and all(im.width==1080 for im in slices)
    assert sum(im.height for im in slices)-120*(len(slices)-1)==height
    for a,b in zip(slices,slices[1:]):
        assert a.crop((0,a.height-120,1080,a.height)).tobytes()==b.crop((0,0,1080,120)).tobytes()
    assert slices[-1].getpixel((1079,slices[-1].height-1))==(255,0,0)

@pytest.mark.parametrize(("expr","rule","first"),[
    ("每周五下午4点写周报","FREQ=WEEKLY;BYDAY=FR","12-04 16:00"),
    ("每月10号报税","FREQ=MONTHLY;BYMONTHDAY=10","12-10 00:00"),
    ("每日9点","FREQ=DAILY","12-03 09:00"),
    ("每个工作日9点","FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR","12-03 09:00"),
    ("每周一、三下午5点","FREQ=WEEKLY;BYDAY=MO,WE","12-02 17:00"),
    ("每两周周五10点","FREQ=WEEKLY;INTERVAL=2;BYDAY=FR","12-04 10:00"),
    ("每月最后一天","FREQ=MONTHLY;BYMONTHDAY=-1","12-31 00:00")])
def test_recurrence(app,expr,rule,first):
    db,cfg = app
    due = parse_time(expr,BASE,"Asia/Shanghai")
    if not due.all_day:
        rule += f";BYHOUR={due.due.hour};BYMINUTE={due.due.minute};BYSECOND=0"
    assert due.rrule==rule and due.due.strftime("%m-%d %H:%M")==first
    i = db.create_todo("me",expr,int(due.due.timestamp()),rrule=rule,all_day=due.all_day)
    refresh_views(db,cfg,BASE)
    if not due.all_day:
        assert b"BEGIN:VTIMEZONE" in (cfg["data_dir"]/"calendar.ics").read_bytes()
    event, = Calendar.from_ical((cfg["data_dir"]/"calendar.ics").read_bytes()).walk("VEVENT")
    assert event["rrule"].to_ical().decode().split(";")[0]==rule.split(";")[0]
    reply = try_handle_quick_command(db,cfg,"me",f"#{i} ok",BASE)
    row = db.get_todo("me",i)
    assert "下一期" in reply.reply_text and row["status"]=="open" and row["seq"]==1
    assert row["due_at"]>due.due.timestamp() and row["remind_at"]==row["due_at"]-(0 if due.all_day else 900)
    assert db.one("SELECT kind FROM events")[0]=="todo_done"
    late = due.due+timedelta(days=100)
    Scheduler(db,cfg,{},late.timestamp).tick()
    assert db.get_todo("me",i)["due_at"]>late.timestamp()
    try_handle_quick_command(db,cfg,"me",f"#{i} 取消",late)
    assert db.get_todo("me",i)["status"]=="cancelled"

@pytest.mark.asyncio
async def test_zip_and_voice(app):
    db,cfg = app
    root = cfg["data_dir"]
    doc = Document()
    doc.add_paragraph("入账凭证")
    book = Workbook()
    book.active.append(["实付"])
    archive = root/"inbox/资料.zip"
    with ZipFile(archive,"w") as package:
        for obj,filename in [(doc,"合同.docx"),(book,"预算.xlsx")]:
            content = io.BytesIO()
            obj.save(content)
            package.writestr("aaaa"+Path(filename).suffix,content.getvalue())
        package.writestr("../evil.txt","OUTSIDE")
    archive.write_bytes(archive.read_bytes().replace(b"aaaa.docx","合同.docx".encode("gbk"))
                        .replace(b"aaaa.xlsx","预算.xlsx".encode("gbk")))
    text,_ = extract_attachment(root,attachment("资料.zip"))
    assert all(s in text for s in ("合同.docx","预算.xlsx","入账凭证","实付"))
    assert "OUTSIDE" not in text and not (root/"evil.txt").exists()
    cfg["whitelist"]["wecom_users"] = ["1"]
    inbox = Inbox(db,cfg)
    await WeCom.receive(SimpleNamespace(inbox=inbox),{"body":{"from":{"userid":"1"},"msgid":"a","msgtype":"voice",
        "voice":{"content":"明天开会"}}})
    assert "【语音转写】明天开会" in db.one("SELECT raw_text FROM messages")[0]
    inbox._flush(("wecom","wecom:1"),inbox.groups["wecom","wecom:1"])

def test_backup_retention(app):
    db,cfg = app
    root = cfg["data_dir"]
    ident = db.create_task("me","保留","doc")
    for path in ("inbox/old","inbox/pending","artifacts/old","inbox/template.docx"):
        file = root/path
        file.write_text("材料","utf8")
        os.utime(file,(1,1))
    db.one("INSERT INTO messages(channel,chat_key,sender_id,msg_id,created_at,attachments_json,task_id) VALUES('web','me','u','1',0,?,?)",
           (json.dumps([{"rel_path":"inbox/pending"}]),ident),write=True)
    db.one("INSERT INTO task_revisions(task_id,version,instruction,structured_spec,model_used,created_at) VALUES(?,1,'',?,'',0)",
           (ident,json.dumps({"template_path":"inbox/template.docx"})),write=True)
    for i in range(10):
        db.daily_maintenance(BASE+timedelta(days=i))
    copies = sorted((root/"backups").glob("*.db"))
    assert len(copies)==7 and copies[0].stem.endswith("12-05")
    with sqlite3.connect(copies[-1]) as snapshot:
        assert snapshot.execute("PRAGMA integrity_check").fetchone()==("ok",)
        assert snapshot.execute("SELECT title FROM tasks").fetchone()==("保留",)
    assert not (root/"inbox/old").exists()
    assert all((root/p).exists() for p in ("inbox/pending","artifacts/old","inbox/template.docx"))

@pytest.mark.asyncio
async def test_template_versions_preferences_search(app):
    db,cfg = app
    root = cfg["data_dir"]
    ref = attachment("原合同.docx")
    doc = Document()
    p = doc.add_paragraph()
    run = p.add_run("{{甲方")
    run.bold = True
    run.font.name = "SimSun"
    run._element.rPr.rFonts.set(qn("w:eastAsia"),"宋体")
    p.add_run("名称}}")
    doc.add_table(rows=1,cols=2).cell(0,0).text="乙方电话"
    doc.save(root/ref.rel_path)
    inbox = Inbox(db,cfg)
    async with TestClient(TestServer(create_app(inbox))) as client:
        assert (await client.post("/api/preferences",json={"text":"# PRIVATE_COMMENT\n行文简练"})).status==200
        assert (await (await client.get("/api/preferences")).json())["text"].endswith("行文简练")
    specs = []
    async def call(role,prompt,contract,*args):
        assert "行文简练" in prompt and "PRIVATE_COMMENT" not in prompt
        if not specs:
            path = db.one("SELECT json_extract(attachments_json,'$[0].rel_path') FROM messages")[0]
            spec = dict(kind="template_docx",template_path=path,title="采购合同",replacements={"{{甲方名称}}":"甲公司"},
                        table_cells=[dict(table=0,row=0,col=1,value="123")])
            result = ExtractionResult(intent="doc",title="采购合同",deliverable={"blueprint":spec})
            specs.append(spec)
        elif contract is ExtractionResult:
            result = ExtractionResult(intent="followup",title="采购合同",inherit_task_id=1)
        else:
            assert "template_docx" in prompt and "乙方电话" in prompt
            result = DeliverableSpec(blueprint={**specs[0],"replacements":{},"formats":["pdf"],
                    "table_cells":[dict(table=0,row=0,col=1,value="456")]})
        return SimpleNamespace(value=result,note="",model="fixture")
    for day,text in enumerate(["用模板填采购合同","改昨天合同的电话并导 PDF"]):
        now = (BASE+timedelta(days=day)).timestamp()
        msg = InboundEnvelope(channel="web",chat_key="web:local",sender_id="me",msg_id=str(day),raw_text=text,
                              created_at=int(now),attachments=[] if day else [ref])
        task = await inbox.submit(msg)
        inbox._flush(("web","web:local"),inbox.groups["web","web:local"])
        await Engine(db,cfg,SimpleNamespace(call=call),lambda:now).run_once(task)
    for i,phone in enumerate(["123","456"],1):
        folder = root/f"artifacts/T001/v{i}"
        doc = Document(next(folder.glob("*.docx")))
        assert doc.paragraphs[0].text=="甲公司" and doc.paragraphs[0].runs[0].bold
        assert doc.paragraphs[0].runs[0]._element.rPr.rFonts.get(qn("w:eastAsia"))=="宋体"
        assert doc.tables[0].cell(0,1).text==phone
    assert next(folder.glob("*.pdf")).stat().st_size>100
    assert db.search_tasks("web:local","购合")[0]["id"]==db.search_tasks("web:local","购合同")[0]["id"]==1

def test_company_sheet_and_pptx(app):
    db,cfg = app
    root = cfg["data_dir"]
    book = Workbook()
    sheet = book.active
    sheet.title = "报销单"
    sheet.merge_cells("A1:B1")
    sheet["A1"] = "申请人"
    sheet["A1"].font = Font(bold=True)
    sheet.column_dimensions["B"].width = 25
    sheet["A3"] = "=SUM(A2:B2)"
    from openpyxl.chart import BarChart, Reference
    chart = BarChart()
    chart.add_data(Reference(sheet,min_col=1,min_row=2,max_row=3))
    sheet.add_chart(chart,"E2")
    ref = attachment("公司模板.xlsx")
    book.save(root/ref.rel_path)
    text,_ = extract_attachment(root,ref)
    assert all(x in text for x in ("A1:B1","A1=申请人","A3==SUM"))
    ir = DeliverableSpec(blueprint=dict(kind="template_xlsx",title="出差",template_path=ref.rel_path,
        patches=[dict(sheet="报销单",cell=coord,value=value) for coord,value in [("B1","甲"),("A2",3),("A3",999)]]))
    with stage(cfg,ir.blueprint,1,1,BASE.date()) as (files,publish):
        publish()
    assert "图表" in files[0]["warning"]
    filled = load_workbook(root/files[0]["rel_path"]).active
    assert len(filled._charts)==1
    assert filled["A1"].value=="甲" and filled["A1"].font.bold and filled.column_dimensions["B"].width==25
    assert filled["A3"].value=="=SUM(A2:B2)" and filled["A2"].value==3
    slide = SheetIR(title="月报",formats=["pptx"],tabs=[dict(name="采购",columns=[{"name":"实付金额"}],rows=[[i] for i in range(20)])])
    with stage(cfg,slide,2,1,BASE.date()) as (files,publish):
        publish()
    deck = Presentation(root/files[0]["rel_path"])
    assert len(deck.slides)==4 and deck.slide_width/deck.slide_height==pytest.approx(16/9,rel=.001)
    tables = [shape.table for page in deck.slides for shape in page.shapes if shape.has_table]
    assert sum(len(t.rows)-1 for t in tables)==20
    assert all(page._element.xpath(".//a:ea[@typeface]") for page in deck.slides)

@pytest.mark.asyncio
async def test_signed_views(app,monkeypatch):
    db,cfg = app
    cfg["web"]["host"]="0.0.0.0"
    monkeypatch.setenv(cfg["web"]["token_env"],"test-secret")
    folder = cfg["data_dir"]/"artifacts/T001/v1"
    folder.mkdir(parents=True)
    (folder/"报告.html").write_text("<p>报告</p>","utf8")
    refresh_views(db,cfg)
    async with TestClient(TestServer(create_app(Inbox(db,cfg)))) as client:
        path = "/preview/T001/v1/报告.html"
        signed = signed_path(cfg,path)
        response = await client.get(signed)
        assert response.status==200 and response.headers["Content-Disposition"]=="inline"
        assert "sandbox" in response.headers["Content-Security-Policy"] and "报告" in await response.text()
        for bad in [signed.replace("v1","v2"),signed_path(cfg,path,int(time.time())-1),signed+"0"]:
            assert (await client.get(bad)).status==403
        assert (await client.get("/board")).status==401
        page = await client.get(signed_path(cfg,"/board"))
        assert page.status==200
        import html,re
        src = re.search(r'<script src="([^"]+)"',await page.text())[1]
        assert (await client.get(html.unescape(src))).status==200
        assert (await client.get("/api/state"+signed[signed.index("?"):])).status==401
        assert (await client.get("/board",headers={"Authorization":"Bearer test-secret"})).status==200

@pytest.mark.asyncio
async def test_engine_indexes_fields_and_recurring_todo(app):
    db,cfg = app
    task = db.create_task("web:local","十二月结算","doc",now=BASE.timestamp())
    bp = dict(kind="sheet",title="部门报销明细",tabs=[dict(name="成本预算",columns=[{"name":"交通补助金额"}],rows=[[50]])])
    result = ExtractionResult(intent="doc",title="十二月结算",todos=[dict(title="交周报",raw_time_expr="每周五下午4点")],
                              deliverable={"blueprint":bp})
    async def call(*args):
        return SimpleNamespace(value=result,model="fixture",note="")
    await Engine(db,cfg,SimpleNamespace(call=call),BASE.timestamp).run_once(task)
    for term in ("报销","预算","通补助","交周报"):
        assert [r["id"] for r in db.search_tasks("web:local",term)]==[task]
        assert not db.search_tasks("other",term)
    assert db.one("SELECT rrule FROM todos")[0]=="FREQ=WEEKLY;BYDAY=FR;BYHOUR=16;BYMINUTE=0;BYSECOND=0"

def test_migrate_old_index(app):
    db,_ = app
    ident = db.create_task("me","甲乙丙丁戊","qa")
    with db.connect(True) as c:
        c.execute("ALTER TABLE todos DROP COLUMN rrule")
        c.execute("DROP TABLE tasks_fts")
        c.execute("CREATE VIRTUAL TABLE tasks_fts USING fts5(title, summary_capsule,content='tasks',content_rowid='id')")
    for _ in range(2):
        db = Database(db.path)
        assert "trigram" in db.one("SELECT sql FROM sqlite_master WHERE name='tasks_fts'")[0]
        assert db.one("SELECT rowid FROM tasks_fts WHERE tasks_fts MATCH '乙丙丁'")[0]==ident
        assert "rrule" in {row[1] for row in db.rows("PRAGMA table_info(todos)")}

def test_projection_windows(app):
    db,cfg = app
    old = int((BASE-timedelta(days=31)).timestamp())
    for title in ("old done","old open","new done"):
        i = db.create_todo("me",title,old,now=old)
        if "done" in title:
            db.update_todo("me",i,"done",old if title.startswith("old") else int(BASE.timestamp()))
    for i in range(201):
        db.create_task("me",str(i),"qa",now=BASE.timestamp())
    refresh_views(db,cfg,BASE)
    root = cfg["data_dir"]
    payload = json.loads((root/"board-data.js").read_text("utf8").split("=",1)[1].strip().rstrip(";"))
    assert len(payload["tasks"])==200 and {r["title"] for r in payload["todos"]}=={"old open","new done"}
    assert {str(t["SUMMARY"]) for t in Calendar.from_ical((root/"calendar.ics").read_bytes()).walk("VTODO")}=={"old open","new done"}

def test_zip_member_limits(app):
    from zipfile import ZIP_DEFLATED
    _,cfg = app
    root = cfg["data_dir"]
    ref = attachment("bundle.zip")
    with ZipFile(root/ref.rel_path,"w",ZIP_DEFLATED) as package:
        with package.open("oversize.txt","w") as stream:
            for _ in range(51):
                stream.write(b"a"*1024**2)
        package.writestr("__MACOSX/ignored.txt","hidden")
        for i in range(31):
            package.writestr(f"{i}.txt",f"record-{i:02}")
    text,_ = extract_attachment(root,ref)
    assert "hidden" not in text and "oversize" not in text
    assert "record-29" in text and "record-30" not in text

@pytest.mark.parametrize("hour",[9,21])
def test_daily_maintenance(app,hour):
    db,cfg = app
    evening = BASE.replace(hour=hour,minute=30)
    scheduler = Scheduler(db,cfg,{},evening.timestamp)
    scheduler.tick()
    path = cfg["data_dir"]/f"backups/assistant-{BASE.date()}.db"
    stamp = path.stat().st_mtime_ns
    scheduler.tick()
    assert path.stat().st_mtime_ns==stamp

def test_live_backup_snapshot(app):
    db,cfg = app
    dest = cfg["data_dir"]/"backups/live.db"
    ident = db.create_task("me","原始记录","qa")
    with db.connect(True) as writer:
        writer.execute("UPDATE tasks SET title='新记录' WHERE id=?",(ident,))
        db.backup_online(dest)
    with sqlite3.connect(dest) as snapshot:
        assert snapshot.execute("SELECT title FROM tasks").fetchone()[0]=="原始记录"
    assert db.one("SELECT title FROM tasks")[0]=="新记录"

@pytest.mark.asyncio
async def test_board_completion_and_pdf_preview(app):
    db,cfg = app
    cfg["web"]["public_base_url"]="https://documents.example"
    due = parse_time("每周五下午4点",BASE,"Asia/Shanghai")
    i = db.create_todo("me","周报",int(due.due.timestamp()),rrule=due.rrule)
    ir = SheetIR(title="核对清单",formats=["pdf"],tabs=[dict(name="检查",columns=[{"name":"序号"}],rows=[[1]])])
    with stage(cfg,ir,1,1,BASE.date()) as (files,publish):
        publish()
    link = preview_link(cfg,files[0])
    async with TestClient(TestServer(create_app(Inbox(db,cfg)))) as client:
        assert (await client.get("/board")).status==200
        api = f"/api/todos/{i}/action"
        reply = await client.post(api,json={"action":"ok","seq":0})
        assert "已自动顺延" in (await reply.json())["result"]
        assert (await client.post(api,json={"action":"ok","seq":0})).status==409
        assert db.get_todo("me",i)["seq"]==1
        response = await client.get(link.removeprefix(cfg["web"]["public_base_url"]))
        assert response.headers["Content-Security-Policy"]=="default-src 'none'; object-src 'self'; frame-ancestors 'self'"
        assert response.headers["Content-Disposition"]=="inline" and (await response.read()).startswith(b"%PDF-")

def test_recurring_snooze_and_midnight(app):
    db,cfg = app
    zone = cfg["app"]["timezone"]
    due = parse_time("每天12点", BASE-timedelta(hours=1),zone)
    ident = db.create_todo("me","午餐",int(due.due.timestamp()),rrule=due.rrule)
    for action in ["+2h","ok"]:
        try_handle_quick_command(db,cfg,"me",f"#{ident} {action}",BASE)
    assert db.get_todo("me",ident)["due_at"]==(BASE+timedelta(days=1)).timestamp()
    today = parse_time("每日签到",BASE,zone)
    assert today.due==BASE.replace(hour=0)
    ident = db.create_todo("me","签到",int(today.due.timestamp()),rrule=today.rrule,all_day=True)
    Scheduler(db,cfg,{},(BASE+timedelta(days=1)).timestamp).tick()
    assert db.get_todo("me",ident)["due_at"]==(today.due+timedelta(days=1)).timestamp()
    assert parse_time("每月31号",BASE.replace(month=2),zone).due.day==28

@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_again",[True,False])
async def test_template_repair(app,invalid_again):
    db,cfg = app
    root = cfg["data_dir"]
    ref = attachment("模板.xlsx")
    book = Workbook()
    book.active.title="明细"
    book.save(root/ref.rel_path)
    inbox = Inbox(db,cfg)
    task = await inbox.submit(InboundEnvelope(channel="web",chat_key="me",sender_id="me",msg_id="1",
        raw_text="按模板填表",created_at=int(BASE.timestamp()),attachments=[ref]))
    inbox._flush(("web","me"),inbox.groups["web","me"])
    stored = json.loads(db.one("SELECT attachments_json FROM messages")[0])[0]["rel_path"]
    prompts = []
    async def call(role,prompt,schema,*args):
        prompts.append(prompt)
        if schema is ExtractionResult:
            result = ExtractionResult(intent="doc",title="填写")
        else:
            sheet = "猜错" if invalid_again or len(prompts)==2 else "明细"
            result = DeliverableSpec(blueprint=dict(kind="template_xlsx",title="填写",template_path=stored,
                patches=[dict(sheet=sheet,cell="A1",value="完成")]))
        return SimpleNamespace(value=result,model="fixture",note="")
    await Engine(db,cfg,SimpleNamespace(call=call),BASE.timestamp).run_once(task)
    assert "template_xlsx" in prompts[1] and "明细" in prompts[1]
    assert len(prompts)==3 and "明细" in prompts[2] and "XFD" in prompts[2]
    if invalid_again:
        assert "明细" in db.one("SELECT text_body FROM deliveries")[0]
    else:
        artifact, = (root/"artifacts").rglob("*.xlsx")
        assert load_workbook(artifact).active["A1"].value=="完成"

def test_zip_image_limit_preserves_text(app):
    _,cfg = app
    root = cfg["data_dir"]
    image = io.BytesIO()
    Image.new("RGB",(2,2)).save(image,"PNG")
    with ZipFile(root/"inbox/pics.zip","w") as archive:
        for n in range(21):
            archive.writestr(f"{n}.png",image.getvalue())
        archive.writestr("tail.txt","last attachment")
    text,images = extract_attachment(root,attachment("pics.zip"))
    assert len(images)==20 and "图片过多已截取前 20 张" in text and "last attachment" in text

def test_preview_key_without_hardlinks(app,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    _,cfg = app
    def unavailable(*args):
        raise OSError("no hard links")
    monkeypatch.setattr(os,"link",unavailable)
    with ThreadPoolExecutor(max_workers=8) as pool:
        links = list(pool.map(lambda _:signed_path(cfg,"/board",123),range(16)))
    assert len(set(links))==1
    assert (cfg["data_dir"]/"preview.key").stat().st_size==32

@pytest.mark.parametrize("kind,patch,hint",[
    ("xlsx",dict(sheet="Sheet",cell="XFE1",value=1),"XFD"),
    ("xlsx",dict(sheet="Sheet",cell="A1048577",value=1),"1048576"),
    *[("docx",dict(table=t,row=r,col=c,value="甲"),"0") for t,r,c in [(1,0,0),(0,1,0),(0,0,1)]]
])
def test_patch_bounds(app,kind,patch,hint):
    from datongling.templates import TemplateBoundsError, validate_bounds
    _,cfg = app
    root = cfg["data_dir"]
    ref = attachment("模板."+kind)
    if kind=="xlsx":
        Workbook().save(root/ref.rel_path)
        fields = {"patches":[patch]}
    else:
        doc = Document()
        doc.add_table(rows=1,cols=1)
        doc.save(root/ref.rel_path)
        fields = {"table_cells":[patch]}
    ir = DeliverableSpec(blueprint=dict(kind="template_"+kind,title="测试",template_path=ref.rel_path,**fields))
    with pytest.raises(TemplateBoundsError,match=hint):
        validate_bounds(root,ir.blueprint)

@pytest.mark.asyncio
async def test_engine_image_and_preference_budgets(app,monkeypatch):
    db,cfg = app
    root = cfg["data_dir"]
    task = db.create_task("me","读取图片","qa",now=BASE.timestamp())
    refs = [attachment(f"{i}.pdf").model_dump() for i in range(2)]
    db.one("INSERT INTO messages(channel,chat_key,sender_id,msg_id,created_at,attachments_json,task_id) VALUES('web','me','u','1',?,?,?)",
           (BASE.timestamp(),json.dumps(refs),task),write=True)
    (root/"偏好.md").write_text("中"*300+"A"*2000,"utf8")
    def extract(root,ref,limit):
        return ref.name, [ref.name]*15
    monkeypatch.setattr("datongling.engine.extract_attachment",extract)
    calls = []
    async def call(role,prompt,schema,images):
        calls.append((prompt,images))
        return SimpleNamespace(value=ExtractionResult(intent="qa",title="完成"),note="",model="fixture")
    await Engine(db,cfg,SimpleNamespace(call=call),BASE.timestamp).run_once(task)
    (prompt,images), = calls
    assert images==["0.pdf"]*15+["1.pdf"]*5
    assert "图片过多已截取前 20 张" in prompt
    assert "中"*300+"A"*1200 in prompt and "A"*1204 not in prompt
