CREATE TABLE IF NOT EXISTS messages ( id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL, chat_key TEXT NOT NULL, sender_id TEXT NOT NULL, msg_id TEXT NOT NULL, reply_to_msg_id TEXT,
    raw_text TEXT NOT NULL DEFAULT '', attachments_json TEXT NOT NULL DEFAULT '[]', task_id INTEGER REFERENCES tasks(id),
    created_at INTEGER NOT NULL, UNIQUE(channel, chat_key, msg_id) );
CREATE TABLE IF NOT EXISTS tasks ( id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id INTEGER REFERENCES tasks(id), chat_key TEXT NOT NULL, title TEXT NOT NULL, intent TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued', latest_ver INTEGER NOT NULL DEFAULT 0,
    summary_capsule TEXT NOT NULL DEFAULT '{}', bot_reply_msg_ids TEXT NOT NULL DEFAULT '[]',
    lease_token TEXT, lease_until INTEGER NOT NULL DEFAULT 0, expires_at INTEGER, created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL );
CREATE INDEX IF NOT EXISTS idx_tasks_claim ON tasks(status, lease_until, created_at);
CREATE TABLE IF NOT EXISTS task_revisions ( id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id), version INTEGER NOT NULL, instruction TEXT NOT NULL,
    structured_spec TEXT NOT NULL, artifacts_json TEXT NOT NULL DEFAULT '[]', model_used TEXT NOT NULL,
    created_at INTEGER NOT NULL, UNIQUE(task_id, version) );
CREATE TABLE IF NOT EXISTS todos ( id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER REFERENCES tasks(id), chat_key TEXT NOT NULL, uid TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
    rrule TEXT NOT NULL DEFAULT '', rrule_anchor_at INTEGER, rrule_due_at INTEGER, rrule_all_day INTEGER,
    raw_time_expr TEXT NOT NULL DEFAULT '', due_at INTEGER NOT NULL, remind_at INTEGER NOT NULL,
    all_day INTEGER NOT NULL DEFAULT 0, priority TEXT NOT NULL DEFAULT 'normal', confidence REAL NOT NULL DEFAULT 1.0,
    status TEXT NOT NULL DEFAULT 'open', seq INTEGER NOT NULL DEFAULT 0, notified_stage INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, completed_at INTEGER );
CREATE INDEX IF NOT EXISTS idx_todos_due ON todos(status, remind_at);
CREATE TABLE IF NOT EXISTS events ( seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER REFERENCES tasks(id), todo_id INTEGER REFERENCES todos(id),
    date_local TEXT NOT NULL, time_local TEXT NOT NULL, kind TEXT NOT NULL, dedupe_key TEXT NOT NULL UNIQUE,
    markdown_line TEXT NOT NULL, created_at INTEGER NOT NULL );
CREATE INDEX IF NOT EXISTS idx_events_date ON events(date_local, seq);
CREATE TABLE IF NOT EXISTS deliveries ( dedupe_key TEXT PRIMARY KEY,
    task_id INTEGER REFERENCES tasks(id), chat_key TEXT NOT NULL, text_body TEXT NOT NULL,
    files_json TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at INTEGER NOT NULL DEFAULT 0, platform_receipt TEXT, updated_at INTEGER NOT NULL );
CREATE INDEX IF NOT EXISTS idx_deliveries_poll ON deliveries(status, next_retry_at);
CREATE TABLE IF NOT EXISTS llm_usage ( call_id TEXT PRIMARY KEY,
    date_local TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, role TEXT NOT NULL,
    reserved_tokens INTEGER NOT NULL DEFAULT 0, actual_tokens INTEGER, status TEXT NOT NULL, latency_ms INTEGER,
    created_at INTEGER NOT NULL );
CREATE INDEX IF NOT EXISTS idx_llm_daily ON llm_usage(date_local, provider, status);
CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5( title, summary_capsule, content='tasks', content_rowid='id', tokenize='trigram' );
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

    CREATE TRIGGER IF NOT EXISTS reminder_INSERT AFTER INSERT ON deliveries
    WHEN new.status='pending' AND new.dedupe_key GLOB 'rem:todo*' AND NOT EXISTS (
        SELECT 1 FROM todos WHERE chat_key=new.chat_key AND status='open'
        AND new.dedupe_key GLOB printf('rem:todo%d:seq%d:stage*',id,seq))
    BEGIN
        UPDATE deliveries SET status='failed' WHERE dedupe_key=new.dedupe_key;
    END;

    CREATE TRIGGER IF NOT EXISTS reminder_UPDATE AFTER UPDATE OF status ON deliveries
    WHEN new.status='pending' AND new.dedupe_key GLOB 'rem:todo*' AND NOT EXISTS (
        SELECT 1 FROM todos WHERE chat_key=new.chat_key AND status='open'
        AND new.dedupe_key GLOB printf('rem:todo%d:seq%d:stage*',id,seq))
    BEGIN
        UPDATE deliveries SET status='failed' WHERE dedupe_key=new.dedupe_key;
    END;

CREATE TRIGGER IF NOT EXISTS invalidate_todo_reminders AFTER UPDATE OF seq ON todos
WHEN old.seq != new.seq BEGIN
    UPDATE deliveries SET status='failed',updated_at=new.updated_at WHERE status='pending'
      AND dedupe_key GLOB printf('rem:todo%d:seq%d:*',old.id,old.seq);
END;
CREATE TRIGGER IF NOT EXISTS set_todo_uid AFTER INSERT ON todos WHEN new.uid='' BEGIN
    UPDATE todos SET uid=printf('todo-%d@datongling.local',new.id) WHERE id=new.id;
END;

CREATE TRIGGER IF NOT EXISTS revision_publication AFTER UPDATE OF staging_dir ON task_revisions
WHEN new.staging_dir IS NOT old.staging_dir BEGIN
    UPDATE tasks SET status=CASE WHEN new.staging_dir IS NULL THEN 'done' ELSE 'publishing' END
      WHERE id=new.task_id;
    UPDATE deliveries SET status=CASE WHEN new.staging_dir IS NULL THEN 'pending' ELSE 'publishing' END
      WHERE dedupe_key=printf('revision:%d:%d',new.task_id,new.version);
END;
