-- insert_message
INSERT INTO messages(channel,chat_key,sender_id,msg_id,reply_to_msg_id,
raw_text,attachments_json,created_at) VALUES(?,?,?,?,?,?,?,?)
ON CONFLICT(channel,chat_key,msg_id) DO NOTHING RETURNING id

-- create_task
INSERT INTO tasks(chat_key,title,intent,parent_id,created_at,updated_at)
VALUES(?,?,?,?,?,?) RETURNING id

-- claim_task
UPDATE tasks SET status='running',lease_token=:token,
lease_until=:now+90,updated_at=:now WHERE id=(SELECT id FROM tasks WHERE
(:target IS NULL OR id=:target) AND (status='queued' OR (status='running' AND lease_until<=:now))
ORDER BY created_at,id LIMIT 1) RETURNING *

-- renew_task
UPDATE tasks SET lease_until=?,updated_at=? WHERE id=? AND status='running'
AND lease_token=? AND lease_until>? RETURNING id

-- finish_task
UPDATE tasks SET status=?,updated_at=?,lease_token=NULL,lease_until=0
WHERE id=? AND status='running' AND lease_token=? AND lease_until>? RETURNING id

-- record_reply
UPDATE tasks SET bot_reply_msg_ids=json_insert(bot_reply_msg_ids,'$[#]',?)
WHERE id=? AND ? NOT IN (SELECT value FROM json_each(bot_reply_msg_ids))

-- find_reply
SELECT * FROM tasks WHERE chat_key=? AND ? IN
(SELECT value FROM json_each(bot_reply_msg_ids)) ORDER BY id DESC LIMIT 1

-- recent_tasks
SELECT id,title,intent,updated_at FROM tasks WHERE chat_key=? AND updated_at>=?
ORDER BY updated_at DESC,id DESC LIMIT 15

-- search_tasks
SELECT t.* FROM tasks_fts f JOIN tasks t ON t.id=f.rowid
WHERE tasks_fts MATCH ? AND t.chat_key=? ORDER BY rank LIMIT 15

-- search_by_substring
SELECT * FROM tasks WHERE chat_key=? AND (title LIKE ? ESCAPE '\' OR summary_capsule LIKE ? ESCAPE '\')
ORDER BY updated_at DESC,id DESC LIMIT 15

-- add_revision
INSERT INTO task_revisions(task_id,version,instruction,structured_spec,
artifacts_json,model_used,created_at) VALUES(?,?,?,?,?,?,?)

-- advance_version
UPDATE tasks SET latest_ver=latest_ver+1,updated_at=? WHERE id=?
AND status='running' AND lease_token=? AND lease_until>? RETURNING latest_ver

-- create_todo
INSERT INTO todos(chat_key,title,due_at,remind_at,all_day,raw_time_expr,
task_id,priority,confidence,created_at,updated_at,rrule,rrule_anchor_at,uid) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'')

-- record_todo_event
INSERT INTO events(todo_id,date_local,time_local,kind,dedupe_key,markdown_line,
created_at) VALUES(?,?,?,?,?,?,?)

-- append_event
INSERT INTO events(kind,dedupe_key,markdown_line,date_local,time_local,
created_at,task_id,todo_id) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING RETURNING seq

-- enqueue_delivery
INSERT INTO deliveries(dedupe_key,chat_key,text_body,files_json,
task_id,updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING RETURNING dedupe_key

-- claim_delivery
UPDATE deliveries SET status='sending',attempts=attempts+1,updated_at=?
WHERE dedupe_key=(SELECT dedupe_key FROM deliveries WHERE status='pending' AND next_retry_at<=?
ORDER BY next_retry_at,updated_at,dedupe_key LIMIT 1) RETURNING *

-- finish_delivery
UPDATE deliveries SET status=?,platform_receipt=?,next_retry_at=?,updated_at=?
WHERE dedupe_key=? AND status='sending' AND attempts=? RETURNING dedupe_key

-- requeue_unknown
UPDATE deliveries SET status='pending',attempts=CASE WHEN ? THEN 0 ELSE attempts END,next_retry_at=0,
updated_at=? WHERE dedupe_key=? AND (status='unknown' OR (? AND status='failed'))

-- reserve_gpt_quota
INSERT INTO llm_usage(call_id,date_local,provider,model,role,reserved_tokens,status,created_at)
SELECT :id,:day,'openai',:model,:role,:tokens,'reserved',:now FROM (
    SELECT count(*) AS calls_used,coalesce(sum(coalesce(actual_tokens,reserved_tokens)),0) AS tokens_used
    FROM llm_usage WHERE date_local=:day AND provider='openai' AND status IN ('ok','reserved')
) WHERE calls_used < :calls AND tokens_used + :tokens <= :quota
ON CONFLICT(call_id) DO NOTHING RETURNING call_id

-- finalize_llm_usage
UPDATE llm_usage SET actual_tokens=?,status=?,latency_ms=?,model=coalesce(?,model)
WHERE call_id=? AND status='reserved' RETURNING call_id

-- start_llm_usage
INSERT INTO llm_usage(call_id,date_local,provider,model,role,reserved_tokens,status,
created_at) VALUES(?,?,?,?,?,?,'reserved',?)

-- complete_revision
UPDATE tasks SET title=?,intent=?,latest_ver=?,summary_capsule=?,status='done',
expires_at=NULL,updated_at=? WHERE id=? AND chat_key=? AND latest_ver=? AND status IN ('done','waiting_user') RETURNING id

-- latest_waiting_task
SELECT * FROM tasks WHERE chat_key=? AND status='waiting_user' AND expires_at>?
ORDER BY updated_at DESC,id DESC LIMIT 1

-- recent_finished_tasks
SELECT id,title,updated_at FROM tasks WHERE chat_key=? AND latest_ver>0 AND status='done' AND
updated_at>=? ORDER BY updated_at DESC,id DESC LIMIT 15

-- expire_waiting
UPDATE tasks SET status='cancelled',updated_at=? WHERE
status='waiting_user' AND expires_at<=? RETURNING id

-- briefing_artifacts
SELECT t.chat_key,t.title,r.artifacts_json FROM task_revisions r JOIN tasks t
ON t.id=r.task_id WHERE r.created_at>=? AND r.created_at<? AND r.staging_dir IS NULL

-- briefing_todos
SELECT * FROM todos WHERE status='pending_confirmation' OR (status='open' AND due_at<?)
OR (status='done' AND completed_at>=? AND completed_at<?) ORDER BY due_at,id

-- ready_reminders
SELECT * FROM todos WHERE status='open' AND all_day=0 AND
remind_at<=? AND notified_stage<4

-- dismiss_delivery
UPDATE deliveries SET status='dismissed',updated_at=? WHERE dedupe_key=?
AND status IN ('unknown','failed') RETURNING dedupe_key

-- workbench_deliveries
SELECT dedupe_key,status,text_body,chat_key,files_json,updated_at FROM deliveries WHERE status IN ('unknown','failed')
OR (chat_key IN ('web:local','cli:local') AND status='sent') ORDER BY updated_at DESC

-- prepare_message
UPDATE messages SET raw_text=?,attachments_json=?,created_at=?,prepare_state='ready' WHERE
channel=? AND chat_key=? AND msg_id=?

-- daily_artifacts
SELECT artifacts_json FROM task_revisions r JOIN tasks t ON t.id=r.task_id
WHERE chat_key=? AND r.created_at>=? AND r.created_at<? ORDER BY r.id
