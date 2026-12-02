import asyncio
import os
import struct
import sys
import time
import zlib
from datetime import datetime
from zipfile import ZipFile, ZipInfo
from zoneinfo import ZoneInfo

import pymupdf
import pytest
from docx import Document
from icalendar import Calendar
from openpyxl import Workbook, load_workbook

from datongling.config import load_config
from datongling.db import Database
from datongling.exporter import calendar_bytes
from datongling.ingest import extract_zip
from datongling.llm import run_hidden
from datongling.renderers import pdf_file, stage, xlsx_file
from datongling.scheduler import Scheduler
from datongling.schemas import SheetIR, TemplateDocxFill, TemplateXlsxFill
from datongling.templates import fill_template
from datongling.timeparse import try_handle_quick_command


@pytest.fixture
def app(tmp_path):
    cfg = load_config(tmp_path)
    return Database(cfg["data_dir"] / "assistant.db"), cfg


def local(day, hour=9, minute=0):
    return datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}").replace(tzinfo=ZoneInfo("Asia/Shanghai"))


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object")
@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_win32_cli_reaps_grandchild_after_parent_exit(tmp_path, cancel):
    import _winapi

    (tmp_path / "grandchild.py").write_text(
        "import os, time\nfrom pathlib import Path\n"
        "Path('pid').write_text(str(os.getpid()))\ntime.sleep(30)\n", encoding="utf-8")
    (tmp_path / "child.py").write_text(
        "import subprocess, sys\nsubprocess.Popen([sys.executable, 'grandchild.py'], close_fds=False)\n",
        encoding="utf-8")
    command = "import subprocess, sys; subprocess.Popen([sys.executable, 'child.py'], close_fds=False)"
    start = time.monotonic()
    task = asyncio.create_task(run_hidden(sys.executable, ["-c", command], tmp_path, os.environ, b"", 1))
    pid_file = tmp_path / "pid"
    handle = None
    try:
        async with asyncio.timeout(1):
            while not pid_file.exists() or not pid_file.stat().st_size:
                await asyncio.sleep(0.01)
        handle = _winapi.OpenProcess(0x100001, False, int(pid_file.read_text()))
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await task
        assert time.monotonic() - start < (0.5 if cancel else 1.0) + 0.75
        assert _winapi.WaitForSingleObject(handle, 500) == _winapi.WAIT_OBJECT_0
    finally:
        if handle:
            if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0:
                _winapi.TerminateProcess(handle, 1)
            _winapi.CloseHandle(handle)
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(("rule", "all_day"), [
    ("FREQ=DAILY;COUNT=1", False), ("FREQ=DAILY;UNTIL=20240201T010000Z", False),
    ("FREQ=DAILY;UNTIL=20240201", True),
])
def test_exhausted_recurrence_leaves_batch_intact(app, rule, all_day):
    db, cfg = app
    old = local("2024-02-01", hour=0 if all_day else 9).timestamp()
    now = local("2024-02-02")
    expired = db.create_todo("me", "expired", old, rrule=rule, all_day=all_day)
    completed = db.create_todo("me", "completed", old, rrule=rule, all_day=all_day)
    normal = db.create_todo("me", "normal", now.timestamp())
    result = try_handle_quick_command(db, cfg, "me", f"#{completed} ok", now)
    assert "下一期" not in result.reply_text
    Scheduler(db, cfg, {}, now.timestamp).tick()
    assert db.get_todo("me", expired)["status"] == db.get_todo("me", completed)["status"] == "done"
    assert db.one("SELECT 1 FROM deliveries WHERE dedupe_key=?", (f"rem:todo{normal}:seq0:stage2",))


def test_month_end_rollover_delivers_leap_day_once(app):
    db, cfg = app
    ident = db.create_todo("me", "month end", local("2024-01-31").timestamp(),
                          rrule="FREQ=MONTHLY;BYMONTHDAY=-1;BYHOUR=9;BYMINUTE=0;BYSECOND=0")
    now = local("2024-02-29", minute=5)
    scheduler = Scheduler(db, cfg, {}, now.timestamp)
    scheduler.tick()
    scheduler.tick()
    rows = db.rows("SELECT text_body FROM deliveries WHERE dedupe_key GLOB ?", (f"roll:{ident}:*",))
    assert len(rows) == 1 and "09:00" in rows[0][0] and "month end" in rows[0][0]
    assert db.get_todo("me", ident)["due_at"] == local("2024-03-31").timestamp()
    try_handle_quick_command(db, cfg, "me", f"#{ident} ok", now)
    assert db.get_todo("me", ident)["due_at"] == local("2024-03-31").timestamp()


def test_calendar_retains_remaining_count_after_completion(app):
    db, cfg = app
    first = local("2024-03-01")
    ident = db.create_todo("me", "two days", first.timestamp(), rrule="FREQ=DAILY;COUNT=2")
    try_handle_quick_command(db, cfg, "me", f"#{ident} ok", first)
    todo = db.get_todo("me", ident)
    event, = Calendar.from_ical(calendar_bytes([todo], first.tzinfo)).walk("VEVENT")
    assert event.decoded("dtstart") == local("2024-03-02")
    assert event["rrule"]["COUNT"] == [1]


def sheet(text, formats=("xlsx",)):
    return SheetIR(title="Report", formats=formats,
                   tabs=[{"name": "Data", "columns": [{"name": "Text"}], "rows": [[text]]}])


def test_control_characters_allow_six_format_export(app):
    _, cfg = app
    formats = ["docx", "xlsx", "pdf", "pptx", "md", "html"]
    ir = sheet("start\x01\ufffe\tend\nnext", formats)
    with stage(cfg, ir, 1, 1, local("2024-02-01").date()) as (files, publication):
        publication()
    assert {f["fmt"] for f in files} == set(formats)
    paths = {f["fmt"]: cfg["data_dir"] / f["rel_path"] for f in files}
    assert Document(paths["docx"]).tables[0].cell(1, 0).text == "start\tend\nnext"
    book = load_workbook(paths["xlsx"])
    try:
        assert book.active["A2"].value == "start\tend\nnext"
    finally:
        book.close()


def test_merged_word_template_cleans_replacements_and_table_patches(app, tmp_path):
    _, cfg = app
    root = cfg["data_dir"]
    doc = Document()
    doc.add_paragraph("{{name}}")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1))
    doc.save(root / "inbox" / "template.docx")
    ir = TemplateDocxFill(kind="template_docx", title="Report", template_path="inbox/template.docx",
                          replacements={"{{name}}": "A\x01\tB"},
                          table_cells=[{"table": 0, "row": 0, "col": 1, "value": "C\x01\nD"}])
    path = tmp_path / "filled.docx"
    fill_template(root, ir, path, False)
    filled = Document(path)
    assert filled.paragraphs[0].text == "A\tB"
    assert filled.tables[0].cell(0, 0).text == "C\nD"


@pytest.mark.parametrize("text", ["A\x01\tB\nC", "x" * 32767 + "\x01tail"])
def test_merged_excel_template_cleans_and_checks_actual_cell(app, tmp_path, text):
    _, cfg = app
    root = cfg["data_dir"]
    book = Workbook()
    book.active.title = "Data"
    book.active.merge_cells("A1:B1")
    book.save(root / "inbox" / "template.xlsx")
    book.close()
    ir = TemplateXlsxFill(kind="template_xlsx", title="Report", template_path="inbox/template.xlsx",
                          patches=[{"sheet": "Data", "cell": "B1", "value": text}])
    path = tmp_path / "filled.xlsx"
    if len(text) > 32767:
        with pytest.raises(ValueError, match=r"Data!A1.*32772"):
            fill_template(root, ir, path, False)
        assert not path.exists()
    else:
        fill_template(root, ir, path, False)
        book = load_workbook(path)
        try:
            assert book.active["A1"].value == "A\tB\nC"
        finally:
            book.close()


def test_xlsx_checks_length_after_cleaning(tmp_path):
    path = tmp_path / "report.xlsx"
    with pytest.raises(ValueError, match=r"Data!A2.*32771"):
        xlsx_file(path, sheet("x" * 32767 + "tail"))
    assert not path.exists()
    xlsx_file(path, sheet("x" * 32763 + "\x01tail"))
    book = load_workbook(path)
    try:
        assert book.active["A2"].value == "x" * 32763 + "tail"
    finally:
        book.close()


def test_pdf_splits_33000_character_cell_across_pages(app, tmp_path):
    _, cfg = app
    path = tmp_path / "report.pdf"
    pdf_file(path, sheet("Q" * 32997 + "END", ["pdf"]), cfg)
    with pymupdf.open(path) as pdf:
        text = "".join(p.get_text() for p in pdf)
        assert len(pdf) > 1 and text.count("Q") == 32997 and "END" in text


def test_pdf_repeats_a_tall_header_that_fits_on_the_page(app, tmp_path):
    _, cfg = app
    path = tmp_path / "report.pdf"
    ir = SheetIR(title="Report", formats=["pdf"], tabs=[
        {"name": "Data", "columns": [{"name": "heading\n" * 26 + "HEADER_TAIL"}], "rows": [["body"]] * 100},
    ])
    pdf_file(path, ir, cfg)
    with pymupdf.open(path) as pdf:
        assert len(pdf) > 1 and all("HEADER_TAIL" in page.get_text() for page in pdf)


@pytest.mark.asyncio
async def test_cancelled_delivery_is_unknown_and_can_retry(app):
    db, cfg = app
    started = asyncio.Event()

    class Adapter:
        async def send(self, row):
            if row["attempts"] == 1:
                started.set()
                await asyncio.Future()
            return []

    db.enqueue_delivery("cancel", "qq:private:1", "message")
    scheduler = Scheduler(db, cfg, {"qq": Adapter()})
    task = asyncio.create_task(scheduler.deliver())
    async with asyncio.timeout(2):
        await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    state = "SELECT status,attempts FROM deliveries WHERE dedupe_key='cancel'"
    assert tuple(db.one(state)) == ("unknown", 1)
    assert db.requeue_unknown("cancel") and await scheduler.deliver()
    assert tuple(db.one(state)) == ("sent", 2)


@pytest.mark.parametrize("legacy", [False, True])
def test_biweekly_snooze_preserves_original_friday(app, legacy):
    db, cfg = app
    first, snoozed = local("2024-03-01"), local("2024-03-08")
    ident = db.create_todo("me", "fortnightly", first.timestamp(), rrule="FREQ=WEEKLY;INTERVAL=2;BYDAY=FR")
    if legacy:
        with db.connect(True) as connection:
            for column in ("rrule_anchor_at", "rrule_due_at", "rrule_all_day"):
                connection.execute(f"ALTER TABLE todos DROP COLUMN {column}")
        db = Database(db.path)
    try_handle_quick_command(db, cfg, "me", f"推迟 #{ident} 3月8日9点", first)
    todo = db.get_todo("me", ident)
    assert todo["due_at"] == snoozed.timestamp()
    event, = Calendar.from_ical(calendar_bytes([todo], first.tzinfo)).walk("VEVENT")
    assert event.decoded("dtstart") == event["exdate"].dts[0].dt == first
    assert event["rdate"].dts[0].dt == snoozed
    db = Database(db.path)
    try_handle_quick_command(db, cfg, "me", f"#{ident} ok", snoozed)
    assert db.get_todo("me", ident)["due_at"] == local("2024-03-15").timestamp()


def test_early_timed_snooze_consumes_the_original_all_day_occurrence(app):
    db, cfg = app
    first, snoozed = local("2024-03-01", hour=0), local("2024-02-29")
    ident = db.create_todo("me", "fortnightly", first.timestamp(), all_day=True,
                          rrule="FREQ=WEEKLY;INTERVAL=2;BYDAY=FR")
    try_handle_quick_command(db, cfg, "me", f"推迟 #{ident} 2月29日9点", local("2024-02-28"))
    todo = db.get_todo("me", ident)
    assert todo["due_at"] == snoozed.timestamp() and not todo["all_day"]
    try_handle_quick_command(db, cfg, "me", f"#{ident} ok", snoozed)
    todo = db.get_todo("me", ident)
    assert todo["due_at"] == local("2024-03-15", hour=0).timestamp() and todo["all_day"]


@pytest.mark.parametrize(("name", "codec"), [
    ("項目/錦标.txt", "gb18030"), ("項目/錦标.txt", "utf-8"), ("項目/乗.txt", "gb18030"),
])
def test_unflagged_zip_member_names_are_decoded(tmp_path, name, codec):
    path = tmp_path / "legacy.zip"
    encoded = name.encode(codec)
    placeholder = "x" * len(encoded)
    with ZipFile(path, "w") as archive:
        archive.writestr(placeholder, "member contents")
        archive.writestr("../outside.txt", "must not extract")
    path.write_bytes(path.read_bytes().replace(placeholder.encode(), encoded))
    text, images = extract_zip(path, "legacy.zip", 20)
    assert name in text and "member contents" in text
    assert "must not extract" not in text and not images
    path.unlink()


def test_zip_respects_unicode_path_extra_field(tmp_path):
    path = tmp_path / "legacy.zip"
    info = ZipInfo("legacy.txt")
    name = "項目/錦标.txt"
    data = struct.pack("<BI", 1, zlib.crc32(b"legacy.txt")) + name.encode()
    info.extra = struct.pack("<HH", 0x7075, len(data)) + data
    with ZipFile(path, "w") as archive:
        archive.writestr(info, "member contents")
    text, _ = extract_zip(path, "legacy.zip", 20)
    assert name in text and "legacy.txt" not in text
