import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer
from lxml import html
from markdown_it import MarkdownIt
from openpyxl import Workbook

from datongling import __main__ as cli
from datongling.adapters import OneBot, WeCom
from datongling.config import ASSETS, signed_path
from datongling.engine import Engine
from datongling.exporter import refresh_views
from datongling.ingest import Inbox
from datongling.llm import Router
from datongling.renderers import markup
from datongling.scheduler import DeliveryRejected, Scheduler
from datongling.schemas import DocIR, ExtractionResult
from datongling.web_local import create_app
from test_m2 import app


def model_reply(blueprint):
    result = ExtractionResult(intent="doc", title=blueprint["title"], deliverable={"blueprint": blueprint})
    return AsyncMock(return_value=SimpleNamespace(value=result, model="fixture", note=""))


async def publish_report(db, cfg):
    title = "核对 + 50% & 汇总"
    doc = dict(kind="doc", title=title, formats=["md", "html"],
               blocks=[dict(kind="paragraph", text="长" * 33000)])
    ident = db.create_task("web:local", title, "doc")
    await Engine(db, cfg, SimpleNamespace(call=model_reply(doc))).run_once(ident)


def board_snapshot(script):
    return json.loads(script.split("=", 1)[1].strip().removesuffix(";"))


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
async def test_signed_board_artifacts_and_offline_snapshot(app, monkeypatch, host):
    db, cfg = app
    cfg["web"]["host"] = host
    monkeypatch.setenv("WEB_TOKEN", "fixture")
    await publish_report(db, cfg)
    root = cfg["data_dir"]
    disk = (root / "board-data.js").read_bytes()
    offline = board_snapshot(disk.decode())["tasks"][0]["versions"][0]["files"]
    expiry = int(time.time()) + 90
    async with TestClient(TestServer(create_app(Inbox(db, cfg)))) as client:
        page = await client.get(signed_path(cfg, "/board", expiry))
        src, = html.fromstring(await page.text()).xpath("//script[@src]/@src")
        data = await client.get(src)
        online = board_snapshot(await data.text())["tasks"][0]["versions"][0]["files"]
        assert len(offline) == len(online) == 2
        for local, remote in zip(offline, online, strict=True):
            assert remote["name"] == local["name"] and local["href"].startswith("./artifacts/")
            assert (await client.get(local["href"][1:])).status == 401
            link = urlsplit(remote["href"])
            assert link.path.startswith("/preview/") and set(parse_qs(link.query)) == {"sig", "exp"}
            assert int(parse_qs(link.query)["exp"][0]) == expiry
            result = await client.get(remote["href"])
            assert result.status == 200
            assert await result.read() == (root / unquote(local["href"])).read_bytes()
        if host == "127.0.0.1":
            public = await client.get("/board-data.js")
            assert (await public.read()) == disk
    assert (root / "board-data.js").read_bytes() == disk


@pytest.mark.asyncio
async def test_all_day_deadline_across_dst(app):
    db, cfg = app
    zone = ZoneInfo("America/New_York")
    cfg["app"]["timezone"] = zone.key
    day = datetime(2026, 11, 1, tzinfo=zone)
    db.create_todo("me", "全天", int(day.timestamp()), all_day=True)
    refresh_views(db, cfg)
    async with TestClient(TestServer(create_app(Inbox(db, cfg)))) as client:
        state = await (await client.get("/api/state")).json()
    disk = board_snapshot((cfg["data_dir"] / "board-data.js").read_text("utf8"))
    for todo in (state["todos"][0], disk["todos"][0]):
        assert todo["all_day"]
        assert todo["overdue_at"] == int((day + timedelta(days=1)).timestamp())


@pytest.mark.parametrize("template", [False, True])
def test_cli_failed_export_includes_coordinates_and_returns_one(app, monkeypatch, capsys, template):
    db, cfg = app
    title, value = "边界", "长" * 33000
    args = ["datongling", "ask", "整理一下"]
    if template:
        source = cfg["home"] / "表.xlsx"
        book = Workbook()
        book.active.title = title
        book.save(source)
        args += ["-f", str(source)]
        async def reply(*args, **kwargs):
            path, = (cfg["data_dir"] / "inbox").glob("*/*.xlsx")
            return await model_reply(dict(kind="template_xlsx", title=title,
                template_path=path.relative_to(cfg["data_dir"]).as_posix(),
                patches=[dict(sheet=title, cell="B2", value=value)]))()
    else:
        reply = model_reply(dict(kind="sheet", title=title, tabs=[dict(name=title,
            columns=[dict(name="序号"), dict(name="正文")], rows=[["1", value]])]))
    monkeypatch.setattr(Router, "call", reply)
    monkeypatch.setattr(cli, "load_config", lambda **kwargs: cfg)
    monkeypatch.setattr(sys, "argv", args)
    code = cli.main()
    row = db.one("SELECT tasks.status, text_body FROM tasks JOIN deliveries ON tasks.id=deliveries.task_id")
    assert row[0] == "failed"
    assert all(s in row[1] for s in ("边界!B2", "32767", "33000"))
    assert row[1] in capsys.readouterr().out
    assert code == 1


@pytest.mark.parametrize("argv", [["rebuild"], ["bg", "status"]])
def test_bad_toml_cli(argv, tmp_path):
    (tmp_path / "config.toml").write_text("[web\n", "utf8")
    run = subprocess.run([sys.executable, "-m", "datongling", *argv], capture_output=True,
                         env={**os.environ, "DATONGLING_HOME": str(tmp_path), "PYTHONIOENCODING": "utf8"},
                         encoding="utf8", timeout=15)
    assert run.returncode == 1
    lines = (run.stdout + run.stderr).strip().splitlines()
    assert len(lines) == 1 and "配置" in lines[0] and "TOML" in lines[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,limit", [("qq", 4000), ("wecom", 20480)])
@pytest.mark.parametrize("failure", [None, "refused", "timeout"])
async def test_multichunk_delivery_outcome(app, monkeypatch, channel, limit, failure):
    db, cfg = app
    inbox = Inbox(db, cfg)
    sent = []
    def acknowledge(text):
        sent.append(text)
        if len(sent) == 2 and failure:
            if failure == "timeout":
                raise TimeoutError()
            if channel == "qq":
                raise DeliveryRejected()
            raise RuntimeError("Reply ack error: refused")
        return {"message_id": str(len(sent))}
    if channel == "qq":
        adapter = OneBot(inbox)
        async def qq_send(action, **params):
            assert action == "send_private_msg" and params["auto_escape"]
            return acknowledge(params["message"])
        monkeypatch.setattr(adapter, "api", qq_send)
        chat = "qq:private:12"
    else:
        for name in ("bot_id_env", "secret_env"):
            monkeypatch.setenv(cfg["wecom"][name], "fixture")
        adapter = WeCom(inbox)
        adapter.ready.set()
        async def wecom_send(chat, frame):
            return {"body": acknowledge(frame["markdown"]["content"])}
        monkeypatch.setattr(adapter.client, "send_message", wecom_send)
        chat = "wecom:12"
    prefix = "首行\n"
    message = prefix + "好🙂" * limit
    db.enqueue_delivery("long", chat, message)
    sched = Scheduler(db, cfg, {channel: adapter})
    assert await sched.deliver()
    row = db.one("SELECT status, platform_receipt FROM deliveries")
    assert sent[0] == prefix and all(0 < len(part.encode()) <= limit for part in sent)
    if failure:
        assert row[0] == "unknown" and len(sent) == 2
    else:
        assert row[0] == "sent" and "".join(sent) == message
        assert json.loads(row[1]) == [str(i + 1) for i in range(len(sent))]
    assert not await sched.deliver()


def test_plain_markers_remain_paragraphs():
    values = ["# 原文", "## 原文", "> 引文", "- 项目", "* 项目", "+ 项目", "1. 序号", "23) 序号", "---",
              "    # 缩进", "\t- 缩进"]
    ir = DocIR(title="语义", blocks=[dict(kind="paragraph", text=s) for s in values])
    for body in (MarkdownIt().render(markup(ir, "md")), markup(ir, "html")):
        doc = html.fromstring(body)
        assert [p.text_content() for p in doc.xpath("//p")] == values
        assert not doc.xpath("//ul|//ol|//blockquote|//hr|//h2|//pre")


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [[], 7, "text", None])
async def test_json_post_requires_object(app, value):
    db, cfg = app
    todo = db.create_todo("me", "确认", int(time.time()))
    async with TestClient(TestServer(create_app(Inbox(db, cfg)))) as client:
        for path in ("/api/ask", f"/api/todos/{todo}/action", "/api/preferences", "/api/config/keys"):
            response = await client.post(path, data=json.dumps(value), headers={"Content-Type": "application/json"})
            assert response.status == 400, path


def chromium():
    for name in ("chromium", "google-chrome", "chromium-browser", "msedge"):
        if path := shutil.which(name):
            return path
    for env, name in (("PROGRAMFILES", "Google/Chrome/Application/chrome.exe"),
                      ("PROGRAMFILES(X86)", "Microsoft/Edge/Application/msedge.exe")):
        if os.getenv(env) and (path := Path(os.environ[env]) / name).is_file():
            return str(path)
    pytest.skip("Chromium browser required for DOM integration")


@pytest.mark.asyncio
async def test_three_pages_in_browser(app, tmp_path, monkeypatch):
    browser = chromium()
    async def dom(url):
        args = [browser, "--headless", "--disable-gpu", "--disable-extensions", "--disable-background-networking",
                "--no-first-run", "--no-default-browser-check", f"--user-data-dir={tmp_path / 'browser'}",
                "--virtual-time-budget=2000", "--dump-dom", str(url)]
        if sys.platform == "linux" and os.getuid() == 0:
            args.insert(1, "--no-sandbox")
        run = await asyncio.to_thread(subprocess.run, args, capture_output=True, check=True, timeout=30)
        return html.fromstring(run.stdout.decode("utf8"))
    db, cfg = app
    monkeypatch.setenv("WEB_TOKEN", "fixture")
    today = datetime.now(ZoneInfo(cfg["app"]["timezone"])).replace(hour=0, minute=0, second=0, microsecond=0)
    for title, due, all_day in (("本日", today, True), ("前日", today - timedelta(days=1), True),
                                ("定时", today - timedelta(seconds=1), False)):
        db.create_todo("web:local", title, int(due.timestamp()), all_day=all_day)
    await publish_report(db, cfg)
    blueprint = dict(kind="sheet", title="边界测试", tabs=[dict(name="摘要",
        columns=[dict(name="内容")], rows=[["长" * 33000]])])
    ident = db.create_task("web:local", blueprint["title"], "doc")
    await Engine(db, cfg, SimpleNamespace(call=model_reply(blueprint))).run_once(ident)
    scheduler = Scheduler(db, cfg, {})
    while await scheduler.deliver():
        pass
    async with TestClient(TestServer(create_app(Inbox(db, cfg)))) as client:
        studio = await dom(client.make_url("/?token=fixture"))
        note, = studio.xpath('//*[@id="tasks"]//*[@class="inline-err-note"]')
        assert all(part in note.text_content() for part in ("摘要!A2", "32767", "33000"))
        board = await dom(client.make_url(studio.get_element_by_id("board").get("href")))
        offline = await dom((cfg["data_dir"] / "看板.html").as_uri())
        for page in (studio, board, offline):
            cards = page.get_element_by_id("todos").xpath(".//article")
            assert len(cards) == 3
            for card in cards:
                text = card.text_content()
                assert ("已逾期" in text) == ("本日" not in text)
        href, = board.xpath('//*[@id="tasks"]//a[contains(., ".html")]/@href')
        response = await client.get(href)
        assert response.status == 200
        report = await dom(client.make_url(href))
        assert report.xpath('//main[@class="doc-body"]/p/text()') == ["长" * 33000]
        assert offline.xpath('//*[@id="tasks"]//a[starts-with(@href, "./artifacts/")]')
    for name in ("workbench.html", "看板.html", "report.html"):
        raw = (ASSETS / name).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf")
        assert not any(word in raw for word in (b"innerHTML", b"https://", b"http://"))
