import asyncio, json, os, re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from zoneinfo import ZoneInfo

from icalendar import Alarm, Calendar, Event, Todo

from .config import ASSETS, safe_data_path
from .recurrence.rules import project_recurrence

START, END = "<!-- AUTO-START -->", "<!-- AUTO-END -->"
STATUS = {"open":"待办", "done":"已完成", "cancelled":"已取消", "pending_confirmation":"[待确认时间]"}
BOARD_PREFIX = "window.__BOARD_DATA__ = "

def board_script(board):
    payload = json.dumps(board, ensure_ascii=False).replace("</", "<\\/").replace("\u2028","\\u2028").replace("\u2029","\\u2029")
    return BOARD_PREFIX + payload + ";\n"

def overdue_at(todo, zone):
    if not todo["all_day"]:
        return todo["due_at"]
    tomorrow = datetime.fromtimestamp(todo["due_at"], zone).date() + timedelta(days=1)
    return int(datetime.combine(tomorrow, datetime.min.time(), zone).timestamp())

def atomic_write(path, data):
    data = data.encode("utf-8") if isinstance(data, str) else data
    out = NamedTemporaryFile(dir=path.parent,delete=False)
    temp = Path(out.name)
    try:
        with out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)

def artifact_links(root, artifacts):
    links = []
    for item in json.loads(artifacts):
        try:
            relative = safe_data_path(root,item["rel_path"]).relative_to(root/"artifacts")
        except ValueError:
            continue
        links.append({"name":item["name"], "href":"./artifacts/"+quote(relative.as_posix())})
    return links

def calendar_bytes(todos, zone):
    cal = Calendar()
    cal.add("prodid", "-//Datongling//Todos//ZH")
    cal.add("version", "2.0")
    for row in todos:
        if row["status"] == "pending_confirmation":
            continue
        repeating = bool(row['rrule'])
        item = Event() if repeating else Todo()
        due = datetime.fromtimestamp(row["due_at"], UTC)
        item.add("uid", row["uid"])
        item.add("dtstamp", datetime.fromtimestamp(row["updated_at"], UTC))
        item.add("summary", row["title"])
        item.add("sequence", row["seq"])
        if repeating:
            project_recurrence(item, row, zone)
            item.add("status","CANCELLED" if row["status"]=="cancelled" else "CONFIRMED")
        else:
            item.add("status", {"open":"NEEDS-ACTION","done":"COMPLETED","cancelled":"CANCELLED"}[row["status"]])
            item.add("due", due.astimezone(zone).date() if row["all_day"] else due)
        if row["completed_at"] is not None:
            item.add("completed", datetime.fromtimestamp(row["completed_at"], UTC))
        if row["status"] == "open" and not row["all_day"]:
            alarm = Alarm()
            alarm.add("action", "DISPLAY")
            alarm.add("description", row["title"])
            alarm.add("trigger", timedelta(minutes=-15), parameters={"RELATED":"START" if repeating else "END"})
            item.add_component(alarm)
        cal.add_component(item)
    cal.add_missing_timezones()
    return cal.to_ical()

def markdown(value):
    return re.sub(r"([\\\[\]*_\x60|])", r"\\\1", " ".join(str(value).splitlines())
                  .replace("&","&amp;").replace("<","&lt;").replace(">","&gt;"))

def write_journal(path, day, tasks, todos, events, force=False):
    lines = [START, f"## 今日概览 · {day}", f"{len(tasks)} 项任务 · {len(todos)} 项待办", "", "### 任务与成品"]
    for task in tasks:
        lines.append(f"- T{task['id']:03} {markdown(task['title'])}")
        for rev in task["versions"]:
            lines.extend(f"  - v{rev['version']} [{markdown(a['name'])}](.{a['href']})" for a in rev["files"])
    lines += ["", "### 待办状态", *(f"- #{t['id']} {STATUS[t['status']]} · {markdown(t['title'])}" for t in todos),
              "", "### 事件时间线", *(f"- {e['time_local']} {markdown(e['markdown_line'])}" for e in events), END]
    block = "\n".join(lines).encode()
    old = path.read_bytes() if path.exists() else "## 手工随笔\n".encode()
    left, marker, tail = old.partition(START.encode())
    if marker:
        _, end, right = tail.partition(END.encode())
        if not end:
            raise ValueError(f"{path.name} 的自动区块缺少结束标记")
        if force or tail != block[len(START):] + right:
            atomic_write(path, left + block + right)
    else:
        atomic_write(path, block + b"\n\n" + old)

def refresh_views(db, cfg, now_dt=None, *, rebuild=False):
    root, zone = cfg["data_dir"], ZoneInfo(cfg["app"]["timezone"])
    def day(timestamp):
        return datetime.fromtimestamp(timestamp, zone).date().isoformat()
    today = (now_dt or datetime.now(zone)).astimezone(zone).date().isoformat()
    with db.connect() as c:
        tasks = {r["id"]: {**dict(r), "versions":[]} for r in c.execute(
            "SELECT id,title,status,created_at,updated_at FROM tasks ORDER BY updated_at DESC,id DESC")}
        for r in c.execute("SELECT task_id,version,artifacts_json,created_at FROM task_revisions WHERE staging_dir IS NULL ORDER BY task_id,version"):
            tasks[r["task_id"]]["versions"].append({"version":r["version"], "day":day(r["created_at"]),
                                                    "files":artifact_links(root,r["artifacts_json"])})
        todos = [dict(r) for r in c.execute("SELECT * FROM todos ORDER BY due_at,id")]
        events = [dict(r) for r in c.execute("SELECT * FROM events ORDER BY date_local,time_local,seq")]
    dates = {today, *(e["date_local"] for e in events), *(v["day"] for t in tasks.values() for v in t["versions"])}
    for r in [*tasks.values(), *todos]:
        dates.update(day(r[k]) for k in ("created_at","updated_at","due_at") if k in r)
    dates.update(p.stem for p in (root/"journals").glob("????-??-??.md"))
    for d in sorted(dates):
        daily_tasks = [{**t,"versions":[v for v in t["versions"] if v["day"] == d]} for t in tasks.values()
                       if d in (day(t["created_at"]),day(t["updated_at"])) or any(v["day"] == d for v in t["versions"])]
        write_journal(safe_data_path(root,f"journals/{d}.md"), d, daily_tasks,
                      [t for t in todos if d in map(day,(t["created_at"],t["updated_at"],t["due_at"]))],
                      [e for e in events if e["date_local"] == d], rebuild or d == today)
    now = (now_dt or datetime.now(zone)).timestamp()
    todos = [r for r in todos if r["status"] in ("open","pending_confirmation") or r["updated_at"] >= now-30*86400]
    board = {"generated_at":(now_dt or datetime.now(zone)).isoformat(), "tasks":list(tasks.values())[:200], "events":events[-30:][::-1], "todos":[
        {**{k:t[k] for k in ("id","title","priority","due_at","all_day","rrule")}, "overdue_at":overdue_at(t,zone), "status":STATUS[t["status"]], "due":
         datetime.fromtimestamp(t["due_at"],zone).strftime("%m-%d" if t["all_day"] else "%m-%d %H:%M")} for t in todos]}
    atomic_write(safe_data_path(root,"board-data.js"), board_script(board))
    atomic_write(safe_data_path(root,"看板.html"), ASSETS.joinpath("看板.html").read_bytes())
    atomic_write(safe_data_path(root,"calendar.ics"), calendar_bytes(todos,zone))

class ProjectionDebouncer:
    def __init__(self, db, cfg, delay=2):
        self.db, self.cfg, self.delay = db, cfg, delay
        self.loop = asyncio.get_running_loop()
        self.timer = None
        self.lock = asyncio.Lock()
        db.on_change = lambda: self.loop.call_soon_threadsafe(self.trigger)

    def trigger(self):
        if self.timer:
            self.timer.cancel()
        self.timer = self.loop.call_later(self.delay, lambda: self.loop.create_task(self.flush()))

    async def flush(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        async with self.lock:
            await asyncio.to_thread(refresh_views, self.db, self.cfg)
