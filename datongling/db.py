import json
import sqlite3
import time
from copy import copy
from contextlib import nullcontext
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .config import safe_data_path

DDL = """
CREATE TABLE IF NOT EXISTS messages ( id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL, chat_key TEXT NOT NULL,
    sender_id TEXT NOT NULL, msg_id TEXT NOT NULL,
    reply_to_msg_id TEXT,
    raw_text TEXT NOT NULL DEFAULT '',
    attachments_json TEXT NOT NULL DEFAULT '[]',
    task_id INTEGER REFERENCES tasks(id),
    created_at INTEGER NOT NULL, UNIQUE(channel, chat_key, msg_id) );
CREATE TABLE IF NOT EXISTS tasks ( id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id INTEGER REFERENCES tasks(id),
    chat_key TEXT NOT NULL,
    title TEXT NOT NULL,
    intent TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    latest_ver INTEGER NOT NULL DEFAULT 0,
    summary_capsule TEXT NOT NULL DEFAULT '{}',
    bot_reply_msg_ids TEXT NOT NULL DEFAULT '[]',
    lease_token TEXT, lease_until INTEGER NOT NULL DEFAULT 0,
    expires_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL );
CREATE INDEX IF NOT EXISTS idx_tasks_claim ON tasks(status, lease_until, created_at);
CREATE TABLE IF NOT EXISTS task_revisions ( id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    version INTEGER NOT NULL,
    instruction TEXT NOT NULL,
    structured_spec TEXT NOT NULL,
    artifacts_json TEXT NOT NULL DEFAULT '[]',
    model_used TEXT NOT NULL,
    created_at INTEGER NOT NULL, UNIQUE(task_id, version) );
CREATE TABLE IF NOT EXISTS todos ( id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER REFERENCES tasks(id),
    chat_key TEXT NOT NULL,
    uid TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    raw_time_expr TEXT NOT NULL DEFAULT '',
    due_at INTEGER NOT NULL,
    remind_at INTEGER NOT NULL,
    all_day INTEGER NOT NULL DEFAULT 0,
    priority TEXT NOT NULL DEFAULT 'normal',
    confidence REAL NOT NULL DEFAULT 1.0,
    status TEXT NOT NULL DEFAULT 'open',
    seq INTEGER NOT NULL DEFAULT 0,
    notified_stage INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    completed_at INTEGER );
CREATE INDEX IF NOT EXISTS idx_todos_due ON todos(status, remind_at);
CREATE TABLE IF NOT EXISTS events ( seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER REFERENCES tasks(id),
    todo_id INTEGER REFERENCES todos(id),
    date_local TEXT NOT NULL, time_local TEXT NOT NULL,
    kind TEXT NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    markdown_line TEXT NOT NULL,
    created_at INTEGER NOT NULL );
CREATE INDEX IF NOT EXISTS idx_events_date ON events(date_local, seq);
CREATE TABLE IF NOT EXISTS deliveries ( dedupe_key TEXT PRIMARY KEY,
    task_id INTEGER REFERENCES tasks(id),
    chat_key TEXT NOT NULL,
    text_body TEXT NOT NULL,
    files_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at INTEGER NOT NULL DEFAULT 0,
    platform_receipt TEXT,
    updated_at INTEGER NOT NULL );
CREATE INDEX IF NOT EXISTS idx_deliveries_poll ON deliveries(status, next_retry_at);
CREATE TABLE IF NOT EXISTS llm_usage ( call_id TEXT PRIMARY KEY,
    date_local TEXT NOT NULL,
    provider TEXT NOT NULL, model TEXT NOT NULL, role TEXT NOT NULL,
    reserved_tokens INTEGER NOT NULL DEFAULT 0,
    actual_tokens INTEGER, status TEXT NOT NULL,
    latency_ms INTEGER,
    created_at INTEGER NOT NULL );
CREATE INDEX IF NOT EXISTS idx_llm_daily ON llm_usage(date_local, provider, status);
CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5( title, summary_capsule, content='tasks', content_rowid='id' );
CREATE TRIGGER IF NOT EXISTS tasks_ai AFTER INSERT ON tasks BEGIN
 INSERT INTO tasks_fts(rowid,title,summary_capsule) VALUES(new.id,new.title,new.summary_capsule);
END;
CREATE TRIGGER IF NOT EXISTS tasks_ad AFTER DELETE ON tasks BEGIN
 INSERT INTO tasks_fts(tasks_fts,rowid,title,summary_capsule) VALUES('delete',old.id,old.title,old.summary_capsule);
END;
CREATE TRIGGER IF NOT EXISTS tasks_au AFTER UPDATE OF title,summary_capsule ON tasks BEGIN
 INSERT INTO tasks_fts(tasks_fts,rowid,title,summary_capsule) VALUES('delete',old.id,old.title,old.summary_capsule);
 INSERT INTO tasks_fts(rowid,title,summary_capsule) VALUES(new.id,new.title,new.summary_capsule);
END;
"""

# A late scheduler tick, retry or manual requeue must still refer to the current reminder.
for operation in ("INSERT", "UPDATE OF status"):
    DDL += f"""
    CREATE TRIGGER IF NOT EXISTS reminder_{operation.split()[0]} AFTER {operation} ON deliveries
    WHEN new.status='pending' AND new.dedupe_key GLOB 'rem:todo*' AND NOT EXISTS (
        SELECT 1 FROM todos WHERE chat_key=new.chat_key AND status='open'
        AND new.dedupe_key GLOB printf('rem:todo%d:seq%d:stage*',id,seq))
    BEGIN
        UPDATE deliveries SET status='failed' WHERE dedupe_key=new.dedupe_key;
    END;
    """


def stamp(now=None):
    return int(time.time() if now is None else now)


class Database:
    @classmethod
    def startup(cls, path):
        db = cls(path)
        db.recover_deliveries()
        return db

    def __init__(self, path):
        self.path = Path(path)
        self.on_change = None
        with self.connect() as c:
            c.executescript(DDL)
        with self.connect(True) as c:
            if "prepare_state" not in {r[1] for r in c.execute("PRAGMA table_info(messages)")}:
                c.execute("ALTER TABLE messages ADD COLUMN prepare_state TEXT NOT NULL DEFAULT 'ready'")
            if "staging_dir" not in {r[1] for r in c.execute("PRAGMA table_info(task_revisions)")}:
                c.execute("ALTER TABLE task_revisions ADD COLUMN staging_dir TEXT")

    @contextmanager
    def connect(self, write=False):
        path = safe_data_path(self.path.parent, self.path.name)
        for suffix in ("-wal", "-shm", "-journal"):
            safe_data_path(self.path.parent, path.with_name(path.name + suffix))
        c = sqlite3.connect(path, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.executescript("PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL;"
                            "PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;")
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
            c.commit()
        finally:
            c.close()

    def one(self, sql, args=(), *, write=False):
        with self.connect(write) as c:
            return c.execute(sql, args).fetchone()

    def rows(self, sql, args=()):
        with self.connect() as c:
            return c.execute(sql, args).fetchall()

    def changed(self):
        if self.on_change:
            self.on_change()

    @contextmanager
    def batch(self):
        """Run existing store operations on one connection and notify after commit."""
        with self.connect(True) as connection:
            scoped = copy(self)
            scoped.connect = lambda write=False: nullcontext(connection)
            scoped.on_change = None
            yield scoped
        self.changed()

    def insert_message(self, env):
        args = (env.channel, env.chat_key, env.sender_id, env.msg_id, env.reply_to_msg_id,
                env.raw_text, json.dumps([a.model_dump() for a in env.attachments]), env.created_at)
        return self.one("""INSERT INTO messages(channel,chat_key,sender_id,msg_id,reply_to_msg_id,
            raw_text,attachments_json,created_at) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(channel,chat_key,msg_id) DO NOTHING RETURNING id""", args, write=True) is not None

    def create_task(self, chat_key, title, intent, parent_id=None, now=None):
        t = stamp(now)
        row = self.one("""INSERT INTO tasks(chat_key,title,intent,parent_id,created_at,updated_at)
            VALUES(?,?,?,?,?,?) RETURNING id""", (chat_key,title,intent,parent_id,t,t), write=True)
        self.changed()
        return row[0]

    def claim_task(self, now=None):
        with self.connect(True) as c:
            return c.execute("""UPDATE tasks SET status='running',lease_token=:token,
                lease_until=:now+90,updated_at=:now WHERE id=(SELECT id FROM tasks WHERE
                status='queued' OR (status='running' AND lease_until<=:now)
                ORDER BY created_at,id LIMIT 1) RETURNING *""", {"now": stamp(now), "token": uuid4().hex}).fetchone()

    def renew_task(self, task_id, token, now=None):
        with self.connect(True) as c:
            t = stamp(now)
            return bool(c.execute("""UPDATE tasks SET lease_until=?,updated_at=? WHERE id=? AND
                status='running' AND lease_token=? AND lease_until>?""", (t+90,t,task_id,token,t)).rowcount)

    def finish_task(self, task_id, token, status, now=None):
        if status not in ("done", "failed"):
            raise ValueError("无效终态")
        with self.connect(True) as c:
            t = stamp(now)
            changed = c.execute("""UPDATE tasks SET status=?,updated_at=?,lease_token=NULL,lease_until=0
                WHERE id=? AND status='running' AND lease_token=? AND lease_until>?""",
                (status,t,task_id,token,t)).rowcount
        if changed:
            self.changed()
        return bool(changed)

    def record_reply(self, task_id, msg_id):
        self.one("""UPDATE tasks SET bot_reply_msg_ids=json_insert(bot_reply_msg_ids,'$[#]',?)
                 WHERE id=? AND ? NOT IN (SELECT value FROM json_each(bot_reply_msg_ids))""",
                 (msg_id, task_id, msg_id), write=True)

    def find_reply(self, chat_key, msg_id):
        return self.one("""SELECT * FROM tasks WHERE chat_key=? AND ? IN
            (SELECT value FROM json_each(bot_reply_msg_ids)) ORDER BY id DESC LIMIT 1""", (chat_key,msg_id))

    def recent_tasks(self, chat_key, now=None):
        return self.rows("""SELECT id,title,intent,updated_at FROM tasks WHERE chat_key=? AND updated_at>=?
            ORDER BY updated_at DESC,id DESC LIMIT 15""", (chat_key,stamp(now)-14*86400))

    def search_tasks(self, chat_key, text):
        phrase = '"' + text.replace('"', '""') + '"'
        hits = self.rows("""SELECT t.* FROM tasks_fts f JOIN tasks t ON t.id=f.rowid
            WHERE tasks_fts MATCH ? AND t.chat_key=? ORDER BY rank LIMIT 15""", (phrase,chat_key))
        if hits or not text.strip():
            return hits
        return self.rows("""SELECT * FROM tasks WHERE chat_key=? AND (instr(title,?) OR instr(summary_capsule,?))
            ORDER BY updated_at DESC,id DESC LIMIT 15""", (chat_key,text,text))

    def add_revision(self, task_id, token, instruction, spec, artifacts, model, now=None):
        with self.connect(True) as c:
            t = stamp(now)
            row = c.execute("""UPDATE tasks SET latest_ver=latest_ver+1,updated_at=? WHERE id=?
                AND status='running' AND lease_token=? AND lease_until>? RETURNING latest_ver""",
                (t,task_id,token,t)).fetchone()
            if row is None:
                raise ValueError("任务租约已失效")
            c.execute("""INSERT INTO task_revisions(task_id,version,instruction,structured_spec,
                artifacts_json,model_used,created_at) VALUES(?,?,?,?,?,?,?)""",
                (task_id,row[0],instruction,json.dumps(spec),json.dumps(artifacts),model,t))
        self.changed()
        return row[0]

    def create_todo(self, chat_key, title, due_at, *, all_day=False, raw_time_expr="", task_id=None,
                    priority="normal", confidence=1.0, now=None):
        t = stamp(now)
        with self.connect(True) as c:
            i = c.execute("""INSERT INTO todos(chat_key,title,due_at,remind_at,all_day,raw_time_expr,
                task_id,priority,confidence,created_at,updated_at,uid) VALUES(?,?,?,?,?,?,?,?,?,?,?,'')""",
                (chat_key,title,due_at,due_at if all_day else due_at-900,all_day,raw_time_expr,
                 task_id,priority,confidence,t,t)).lastrowid
            c.execute("UPDATE todos SET uid=? WHERE id=?", (f"todo-{i}@datongling.local",i))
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
            if parsed:
                updates += ",due_at=?,remind_at=?,all_day=?,raw_time_expr=?,confidence=?"
                args.extend([int(parsed.due.timestamp()),parsed.remind_at,parsed.all_day,expr,parsed.confidence])
            row = c.execute(f"UPDATE todos SET {updates} WHERE chat_key=? AND id=? AND status IN ('open','pending_confirmation') RETURNING *",
                            [*args,chat_key,i]).fetchone()
            if row:
                c.execute("""UPDATE deliveries SET status='failed',updated_at=? WHERE status='pending'
                    AND dedupe_key GLOB ?""", (now,f"rem:todo{i}:seq{row['seq']-1}:*"))
                if local_dt:
                    label = {"open":"已改期","done":"已完成","cancelled":"已取消"}[status]
                    c.execute("""INSERT INTO events(todo_id,date_local,time_local,kind,dedupe_key,markdown_line,
                        created_at) VALUES(?,?,?,?,?,?,?)""", (i,local_dt.date().isoformat(),local_dt.strftime("%H:%M"),
                        "todo_"+status,f"todo:{i}:{row['seq']}",f"{label} [#{i}] {row['title']}",now))
        if row:
            self.changed()
        return row

    def append_event(self, kind, key, line, local_dt: datetime, task_id=None, todo_id=None):
        row = self.one("""INSERT INTO events(kind,dedupe_key,markdown_line,date_local,time_local,
            created_at,task_id,todo_id) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING RETURNING seq""",
            (kind,key,line,local_dt.date().isoformat(),local_dt.strftime("%H:%M"),int(local_dt.timestamp()),
             task_id,todo_id), write=True)
        if row:
            self.changed()
        return bool(row)

    def enqueue_delivery(self, key, chat_key, text, files=(), task_id=None):
        return bool(self.one("""INSERT INTO deliveries(dedupe_key,chat_key,text_body,files_json,
            task_id,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING RETURNING dedupe_key""",
            (key,chat_key,text,json.dumps(files),task_id,stamp()), write=True))

    def recover_deliveries(self):
        """Call once on service startup before starting any send workers."""
        self.one("UPDATE deliveries SET status='unknown',updated_at=? WHERE status='sending'", (stamp(),), write=True)

    def claim_delivery(self, now=None):
        t = stamp(now)
        return self.one("""UPDATE deliveries SET status='sending',attempts=attempts+1,updated_at=?
            WHERE dedupe_key=(SELECT dedupe_key FROM deliveries WHERE status='pending' AND next_retry_at<=?
            ORDER BY next_retry_at,updated_at,dedupe_key LIMIT 1) RETURNING *""", (t,t), write=True)

    def finish_delivery(self, key, attempt, outcome, receipt=None, now=None):
        if outcome not in ("sent","retry","failed","unknown"):
            raise ValueError("无效投递结果")
        t = stamp(now)
        status = ("pending" if attempt <= 3 else "failed") if outcome == "retry" else outcome
        retry_at = t + 2**attempt if status == "pending" else 0
        return bool(self.one("""UPDATE deliveries SET status=?,platform_receipt=?,next_retry_at=?,updated_at=?
            WHERE dedupe_key=? AND status='sending' AND attempts=? RETURNING dedupe_key""",
            (status,receipt,retry_at,t,key,attempt), write=True))

    def requeue_unknown(self, key):
        return bool(self.one("""UPDATE deliveries SET status='pending',next_retry_at=0,updated_at=?
            WHERE dedupe_key=? AND status='unknown' RETURNING dedupe_key""", (stamp(),key), write=True))

    def reserve_gpt_quota(self, call_id, date_local, model, role, tokens, max_calls, max_tokens):
        if tokens < 1:
            raise ValueError("预占 Token 数必须为正")
        with self.connect(True) as c:
            calls, used = c.execute("""SELECT count(*),coalesce(sum(coalesce(actual_tokens,reserved_tokens)),0)
                FROM llm_usage WHERE date_local=? AND provider='openai' AND status IN ('ok','reserved')""",
                (date_local,)).fetchone()
            if calls >= max_calls or used + tokens > max_tokens:
                return False
            return bool(c.execute("""INSERT INTO llm_usage(call_id,date_local,provider,model,role,reserved_tokens,
                status,created_at) VALUES(?,?,'openai',?,?,?,'reserved',?) ON CONFLICT(call_id) DO NOTHING""",
                (call_id,date_local,model,role,tokens,stamp())).rowcount)

    def finalize_llm_usage(self, call_id, actual_tokens, status="ok", latency_ms=None):
        if actual_tokens < 0 or status not in ("ok","failed"):
            raise ValueError("无效用量")
        return bool(self.one("""UPDATE llm_usage SET actual_tokens=?,status=?,latency_ms=?
            WHERE call_id=? AND status='reserved' RETURNING call_id""",
            (actual_tokens,status,latency_ms,call_id), write=True))

    def start_llm_usage(self, call_id, day, provider, model, role, tokens):
        self.one("""INSERT INTO llm_usage(call_id,date_local,provider,model,role,reserved_tokens,status,
            created_at) VALUES(?,?,?,?,?,?,'reserved',?)""",
            (call_id,day,provider,model,role,tokens,stamp()),write=True)
