import json, stat, sqlite3, time
from copy import copy
from contextlib import closing, nullcontext, contextmanager, suppress
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .config import safe_data_path
from .recurrence.rules import next_occurrence, recurrence

SQL = dict(section.strip().split("\n",1) for section in
           Path(__file__).with_name("queries.sql").read_text("utf-8").removeprefix("-- ").split("\n-- "))

def stamp(now=None):
    return int(time.time() if now is None else now)

class Database:
    @classmethod
    def startup(cls, path):
        db = cls(path)
        db.recover_deliveries()
        return db

    def __init__(self, path):
        self.path, self.on_change = Path(path), None
        with self.connect() as c:
            c.executescript(Path(__file__).with_name("schema.sql").read_text("utf-8"))
        with self.connect(True) as c:
            for table,column,spec in [
                ("todos","rrule","TEXT NOT NULL DEFAULT ''"),
                ("todos","rrule_anchor_at","INTEGER"), ("todos","rrule_due_at","INTEGER"), ("todos","rrule_all_day","INTEGER"),
                ("messages","prepare_state","TEXT NOT NULL DEFAULT 'ready'"), ("task_revisions","staging_dir","TEXT"),
            ]:
                if column not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")

            definition = c.execute("SELECT sql FROM sqlite_master WHERE name='tasks_fts'").fetchone()[0]
            if "trigram" not in definition.lower():
                c.execute("DROP TABLE tasks_fts")
                c.execute("CREATE VIRTUAL TABLE tasks_fts USING fts5(title,summary_capsule,content='tasks',content_rowid='id',tokenize='trigram')")
                c.execute("INSERT INTO tasks_fts(tasks_fts) VALUES('rebuild')")

    @contextmanager
    def connect(self, write=False):
        path = safe_data_path(self.path.parent, self.path.name)
        for suffix in ("-wal", "-shm", "-journal"):
            # SQLite can unlink a sidecar during inspection. Inspect its directory entry without following links.
            with suppress(FileNotFoundError):
                entry = path.with_name(path.name + suffix).lstat()
                if not stat.S_ISREG(entry.st_mode) or entry.st_nlink > 1 or getattr(entry, "st_reparse_tag", 0):
                    raise ValueError("拒绝数据库旁文件链接")
        c = sqlite3.connect(path, isolation_level=None)
        c.row_factory = sqlite3.Row
        with closing(c):
            c.executescript("PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL;"
                            "PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;")
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
            c.commit()

    def one(self, sql, args=(), *, write=False):
        with self.connect(write) as c:
            return c.execute(sql, args).fetchone()

    def rows(self, sql, args=()):
        with self.connect() as c:
            return c.execute(sql, args).fetchall()

    def backup_online(self,dest_path):
        from tempfile import NamedTemporaryFile
        import os
        dest = safe_data_path(self.path.parent,dest_path)
        if dest == self.path.resolve():
            raise ValueError("备份目标必须与运行库不同")
        dest.parent.mkdir(exist_ok=True)
        with NamedTemporaryFile(dir=dest.parent,delete=False) as out:
            temp = Path(out.name)
        try:
            with self.connect() as c:
                c.commit()
                c.execute("VACUUM INTO ?",(str(temp),))
            os.replace(temp,dest)
        finally:
            temp.unlink(missing_ok=True)
        for old in sorted(dest.parent.glob("assistant-????-??-??.db"),reverse=True)[7:]:
            old.unlink(missing_ok=True)

    def daily_maintenance(self,dt,force=False):
        root = self.path.parent
        dest = safe_data_path(root,f"backups/assistant-{dt.date()}.db")
        if dest.exists() and not force:
            return
        self.backup_online(dest)
        with self.connect(True) as c:
            keep = {r[0] for r in c.execute("""SELECT json_extract(a.value,'$.rel_path')
                FROM messages m JOIN tasks t ON m.task_id=t.id,json_each(m.attachments_json) a
                WHERE t.status NOT IN ('done','cancelled','failed')
                UNION SELECT json_extract(structured_spec,'$.template_path') FROM task_revisions""")}
            for item in (root/"inbox").rglob("*"):
                if item.is_symlink() or not item.is_file() or item.relative_to(root).as_posix() in keep:
                    continue
                if item.stat().st_mtime < dt.timestamp()-90*86400 and item.resolve().is_relative_to(root/"inbox"):
                    item.unlink(missing_ok=True)

    def changed(self):
        if self.on_change:
            self.on_change()

    @contextmanager
    def batch(self):
        with self.connect(True) as connection:
            scoped = copy(self)
            scoped.connect = lambda write=False: nullcontext(connection)
            scoped.on_change = None
            yield scoped
            changed = connection.total_changes
        if changed:
            self.changed()

    def insert_message(self, env):
        args = (env.channel, env.chat_key, env.sender_id, env.msg_id, env.reply_to_msg_id,
                env.raw_text, json.dumps([a.model_dump() for a in env.attachments]), env.created_at)
        return self.one(SQL["insert_message"], args, write=True) is not None

    def create_task(self, chat_key, title, intent, parent_id=None, now=None):
        t = stamp(now)
        with self.batch() as db:
            return db.one(SQL["create_task"], (chat_key,title,intent,parent_id,t,t),write=True)[0]

    def claim_task(self, now=None, task_id=None):
        return self.one(SQL["claim_task"], {"now": stamp(now), "token": uuid4().hex, "target":task_id}, write=True)

    def renew_task(self, task_id, token, now=None):
        t = stamp(now)
        return bool(self.one(SQL["renew_task"], (t+90,t,task_id,token,t),write=True))

    def finish_task(self, task_id, token, status, now=None):
        if status not in ("done", "failed"):
            raise ValueError("无效终态")
        t = stamp(now)
        with self.batch() as db:
            return bool(db.one(SQL["finish_task"], (status,t,task_id,token,t),write=True))

    def record_reply(self, task_id, msg_id):
        self.one(SQL["record_reply"], (msg_id, task_id, msg_id), write=True)

    def find_reply(self, chat_key, msg_id):
        return self.one(SQL["find_reply"], (chat_key,msg_id))

    def recent_tasks(self, chat_key, now=None):
        return self.rows(SQL["recent_tasks"], (chat_key,stamp(now)-14*86400))

    def search_tasks(self, chat_key, text):
        phrase = '"' + text.replace('"', '""') + '"'
        hits = [] if len(text.strip()) < 3 else self.rows(SQL["search_tasks"], (phrase,chat_key))
        if hits or not text.strip():
            return hits
        pattern = "%" + text.replace("\\","\\\\").replace("%","\\%").replace("_","\\_") + "%"
        return self.rows(SQL["search_by_substring"], (chat_key,pattern,pattern))

    def add_revision(self, task_id, token, instruction, spec, artifacts, model, now=None):
        with self.connect(True) as c:
            t = stamp(now)
            row = c.execute(SQL["advance_version"], (t,task_id,token,t)).fetchone()
            if row is None:
                raise ValueError("任务租约已失效")
            c.execute(SQL["add_revision"], (task_id,row[0],instruction,json.dumps(spec),json.dumps(artifacts),model,t))
        self.changed()
        return row[0]

    def create_todo(self, chat_key, title, due_at, *, all_day=False, raw_time_expr="", task_id=None,
                    priority="normal", confidence=1.0, now=None, rrule=""):
        t = stamp(now)
        with self.connect(True) as c:
            i = c.execute(SQL["create_todo"], (chat_key,title,due_at,due_at if all_day else due_at-900,all_day,raw_time_expr,
                 task_id,priority,confidence,t,t,rrule,due_at if rrule else None)).lastrowid
        self.changed()
        return i

    def get_todo(self, chat_key, i):
        return self.one("SELECT * FROM todos WHERE chat_key=? AND id=?", (chat_key,i))

    def update_todo(self, chat_key, i, status, now, parsed=None, expr="", local_dt=None):
        if status not in ("done", "cancelled", "open") or (status == "open") != bool(parsed):
            raise ValueError("无效待办操作")
        with self.connect(True) as c:
            updates = "status=?,seq=seq+1,notified_stage=0,updated_at=?,completed_at=?"
            args = [status,now,now if status == "done" else None]
            prior = c.execute("SELECT * FROM todos WHERE chat_key=? AND id=?", (chat_key,i)).fetchone()
            if prior and prior["rrule"] and status == "done":
                dt = local_dt or datetime.fromtimestamp(now).astimezone()
                rule, due, all_day = recurrence(prior, dt.tzinfo)
                following = next_occurrence(rule, due, all_day, dt)
                if now < prior["due_at"] and c.execute(
                        "SELECT 1 FROM deliveries WHERE dedupe_key=?", (f"roll:{i}:{prior['seq']-1}:catchup",)).fetchone():
                    following = prior["due_at"]  # Acknowledge the delivered occurrence before the next is due.
                updates += ",rrule_due_at=NULL,rrule_all_day=NULL"
                if following is None:
                    updates += ",rrule=''"
                else:
                    updates += ",rrule_anchor_at=coalesce(rrule_anchor_at,due_at),due_at=?,remind_at=?,all_day=?"
                    args = ["open",now,None,following,following-(0 if all_day else 900),all_day]
            if parsed and parsed.rrule:
                updates += ",rrule=?,rrule_anchor_at=?,rrule_due_at=NULL,rrule_all_day=NULL"
                args.extend([parsed.rrule,int(parsed.due.timestamp())])
            elif parsed and prior and prior["rrule"]:
                updates += (",rrule_anchor_at=coalesce(rrule_anchor_at,due_at),"
                            "rrule_due_at=coalesce(rrule_due_at,due_at),rrule_all_day=coalesce(rrule_all_day,all_day)")
            if parsed:
                updates += ",due_at=?,remind_at=?,all_day=?,raw_time_expr=?,confidence=?"
                args.extend([int(parsed.due.timestamp()),parsed.remind_at,parsed.all_day,expr,parsed.confidence])
            row = c.execute(f"UPDATE todos SET {updates} WHERE chat_key=? AND id=? AND status IN ('open','pending_confirmation') RETURNING *",
                            [*args,chat_key,i]).fetchone()
            if row and local_dt:
                label = {"open":"已改期","done":"已完成","cancelled":"已取消"}[status]
                c.execute(SQL["record_todo_event"], (i,local_dt.date().isoformat(),local_dt.strftime("%H:%M"),
                    "todo_"+status,f"todo:{i}:{row['seq']}",f"{label} [#{i}] {row['title']}",now))
        if row:
            self.changed()
        return row

    def append_event(self, kind, key, line, local_dt: datetime, task_id=None, todo_id=None):
        with self.batch() as db:
            return bool(db.one(SQL["append_event"], (kind,key,line,local_dt.date().isoformat(),
                local_dt.strftime("%H:%M"),int(local_dt.timestamp()),task_id,todo_id), write=True))

    def enqueue_delivery(self, key, chat_key, text, files=(), task_id=None):
        return bool(self.one(SQL["enqueue_delivery"], (key,chat_key,text,json.dumps(files),task_id,stamp()), write=True))

    def recover_deliveries(self):
        self.one("UPDATE deliveries SET status='unknown',updated_at=? WHERE status='sending'", (stamp(),), write=True)

    def claim_delivery(self, now=None):
        t = stamp(now)
        return self.one(SQL["claim_delivery"], (t,t), write=True)

    def finish_delivery(self, key, attempt, outcome, receipt=None, now=None):
        if outcome not in ("sent","retry","failed","unknown"):
            raise ValueError("无效投递结果")
        t = stamp(now)
        status = ("pending" if attempt <= 3 else "failed") if outcome == "retry" else outcome
        retry_at = t + 2**attempt if status == "pending" else 0
        return bool(self.one(SQL["finish_delivery"], (status,receipt,retry_at,t,key,attempt), write=True))

    def requeue_unknown(self, key, *, manual=False):
        with self.batch() as db:
            db.one(SQL["requeue_unknown"],(manual,stamp(),key,manual),write=True)
            return bool(db.one("SELECT 1 FROM deliveries WHERE changes()>0 AND dedupe_key=? AND status='pending'",(key,)))

    def reserve_gpt_quota(self, call_id, date_local, model, role, tokens, max_calls, max_tokens):
        if tokens < 1:
            raise ValueError("预占 Token 数必须为正")
        return bool(self.one(SQL["reserve_gpt_quota"],dict(id=call_id,day=date_local,model=model,role=role,
            tokens=tokens,now=stamp(),calls=max_calls,quota=max_tokens),write=True))

    def finalize_llm_usage(self, call_id, actual_tokens, status="ok", latency_ms=None, model=None):
        if actual_tokens < 0 or status not in ("ok","failed"):
            raise ValueError("无效用量")
        return bool(self.one(SQL["finalize_llm_usage"], (actual_tokens,status,latency_ms,model,call_id), write=True))

    def start_llm_usage(self, call_id, day, provider, model, role, tokens):
        self.one(SQL["start_llm_usage"], (call_id,day,provider,model,role,tokens,stamp()),write=True)
