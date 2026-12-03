import asyncio, json, re, time
from contextlib import nullcontext
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from .db import SQL
from .config import safe_data_path, wrap_untrusted
from .exporter import refresh_views
from .ingest import IMAGE_LIMIT, IMAGE_NOTICE, extract_attachment, fetch_article, file_hash
from .llm import Budget, BudgetExceeded, InvalidStructure, Router, compact, text_tokens
from .schemas import AttachmentRef, Contract, DeliverableSpec, ExtractionResult, TodoDraft
from .timeparse import build_14d_anchor_table, reconcile_due_time
from .templates import TemplateBoundsError

class Action(Contract):
    tool: Literal["search_history_tasks","read_task_revision","upsert_todo","render_deliverable","ask_clarification"]
    query: str = ""
    task_id: int | None = None
    todo: TodoDraft | None = None
    deliverable: DeliverableSpec | None = None
    finished: bool = False

class Clarify(ValueError):
    pass

def history(db, parent):
    row = db.one("SELECT structured_spec FROM task_revisions WHERE task_id=? AND version=?",
                 (parent["id"],parent["latest_ver"]))
    spec = compact(json.loads(row[0])) if row else "{}"
    summary = json.loads(parent["summary_capsule"])
    capsule = compact(summary)
    if "key_facts" in summary and text_tokens(capsule)>min(600,1999-text_tokens(spec)):
        remaining = min(600,1999-text_tokens(spec))-text_tokens(compact({**summary,"key_facts":[]}))
        facts = []
        for fact in summary["key_facts"]:
            remaining -= text_tokens(compact(fact))+1
            if remaining<0:
                break
            facts.append(fact)
        capsule = compact({**summary,"key_facts":facts})
    spec_size, capsule_size = text_tokens(spec), text_tokens(capsule)
    if spec_size>1800 or capsule_size>600 or spec_size+capsule_size>1999:
        raise Clarify("上版蓝图超出历史上下文预算，请附上需要修改的表页或段落。")
    return capsule+"\n"+spec

class Engine:
    def __init__(self, db, cfg, router=None, clock=time.time):
        self.db, self.cfg, self.clock = db, cfg, clock
        self.zone = ZoneInfo(cfg["app"]["timezone"])
        self.router = router or Router(db,cfg)

    async def run_once(self,task_id=None):
        now = int(self.clock())
        published = await asyncio.to_thread(self._publish_pending)
        self.db.one("UPDATE tasks SET status='queued' WHERE status='collecting' AND expires_at<=?", (now,),write=True)
        with self.db.batch() as db:
            expired = db.one(SQL["expire_waiting"], (now,now), write=True)
        task = self.db.claim_task(now,task_id)
        if not task:
            if (expired or published) and not self.db.on_change:
                refresh_views(self.db,self.cfg,datetime.fromtimestamp(now,self.zone))
            return
        ident, token = task["id"], task["lease_token"]
        async def renew():
            while True:
                await asyncio.sleep(30)
                if not self.db.renew_task(ident,token,self.clock()):
                    raise RuntimeError("任务租约已失效")
        try:
            async with asyncio.TaskGroup() as group:
                heartbeat = group.create_task(renew())
                try:
                    await self._execute(task)
                except Clarify as exc:
                    self._wait(task,str(exc))
                finally:
                    heartbeat.cancel()
        except asyncio.CancelledError:
            self.db.one("UPDATE tasks SET status='queued',lease_token=NULL,lease_until=0 WHERE id=? AND lease_token=?",(ident,token),write=True)
            raise
        except ExceptionGroup as errors:
            now = datetime.fromtimestamp(self.clock(),self.zone)
            with self.db.batch() as db:
                if not db.finish_task(ident,token,"failed",now.timestamp()):
                    raise
                key, cause = f"error:{ident}", errors.exceptions[0]
                reason = str(cause) if isinstance(cause,(InvalidStructure,BudgetExceeded,TemplateBoundsError)) else "请检查材料和模型配置后重试"
                message = f"⚠️ 任务 T{ident:03} 执行未成功：{reason}"
                db.append_event("error",key,message,now,task_id=ident)
                db.enqueue_delivery(key,task["chat_key"],message,task_id=ident)
        finally:
            if not self.db.on_change:
                refresh_views(self.db,self.cfg,datetime.fromtimestamp(self.clock(),self.zone))
        return ident

    def _wait(self, task, message):
        now = int(self.clock())
        with self.db.batch() as db:
            if not db.finish_task(task["id"],task["lease_token"],"done",now):
                raise RuntimeError("任务租约已失效")
            capsule = compact({"goal":task["title"][:64],"open_items":[message[:64]]})
            db.one("UPDATE tasks SET status='waiting_user',expires_at=?,summary_capsule=? WHERE id=?",
                   (now+72*3600,capsule,task["id"]), write=True)
            db.enqueue_delivery(f"question:{task['id']}",task["chat_key"],message,task_id=task["id"])

    async def _execute(self, task):
        db, chat, ident = self.db, task["chat_key"], task["id"]
        try:
            async with asyncio.timeout(45):
                while True:
                    messages = db.rows("SELECT * FROM messages WHERE task_id=? ORDER BY id", (ident,))
                    if any(m["prepare_state"] == "failed" for m in messages):
                        raise Clarify("材料下载失败，请重新发送附件。")
                    if all(m["prepare_state"] == "ready" for m in messages):
                        break
                    await asyncio.sleep(.2)
        except TimeoutError as exc:
            raise Clarify("材料下载超时，请重新发送附件。") from exc
        text = "\n".join(m["raw_text"] for m in messages) or task["title"]
        recent = db.rows(SQL["recent_finished_tasks"],(chat,self.clock()-14*86400))
        parent = next((p for m in messages if m["reply_to_msg_id"] and
                       (p := db.find_reply(chat,m["reply_to_msg_id"]))),None)
        if not parent and (m := re.search(r"(?<!\w)#?T(\d{1,18})(?!\w)",text)):
            parent = db.one("SELECT * FROM tasks WHERE chat_key=? AND id=? AND status IN ('done','waiting_user')",(chat,int(m[1])))
        if not parent:
            parent = db.one(SQL["latest_waiting_task"],(chat,self.clock()))
        if not parent and recent and recent[0]["updated_at"] >= self.clock()-1800 and re.search("改成|加一列|调整|删掉|下调|上调|改为|再导",text):
            parent = db.one("SELECT * FROM tasks WHERE id=?", (recent[0]["id"],))
        if parent and parent["status"] == "waiting_user":
            original = db.rows("SELECT * FROM messages WHERE task_id=? ORDER BY id",(parent["id"],))
            text = ("\n".join(m["raw_text"] for m in original) or parent["title"]) + "\n补充说明：" + text
            messages = [*original,*messages]
        base = datetime.fromtimestamp(min((m["created_at"] for m in messages),default=task["created_at"]), self.zone)
        materials, images = [], []
        for m in messages:
            for item in json.loads(m["attachments_json"]):
                try:
                    remaining = IMAGE_LIMIT-len(images)
                    part, pics = await asyncio.to_thread(extract_attachment,self.cfg["data_dir"],AttachmentRef(**item),remaining)
                except Exception as exc:
                    part, pics = wrap_untrusted(item.get("name","附件"),f"【附件未读取: {type(exc).__name__}】"), []
                materials.append(part)
                if len(pics)>remaining:
                    materials.append(IMAGE_NOTICE)
                images.extend(pics[:remaining])
        for link in dict.fromkeys(re.findall(r"https?://[^\s<>\"，。]+",text)):
            try:
                materials.append(await fetch_article(link))
            except Exception as exc:
                reason = f"HTTP {exc.response.status_code}" if hasattr(exc,"response") else type(exc).__name__
                materials.append(wrap_untrusted(link,f"【链接未抓取: {exc if isinstance(exc,ValueError) else reason}】"))
        anchors = build_14d_anchor_table(base,self.zone.key)
        prompt = f"当前任务：{text}\n原始时间：{base.isoformat()}\n{anchors}\n" + "\n".join(materials)
        prefs_path = safe_data_path(self.cfg["data_dir"],"偏好.md")
        if prefs_path.exists():
            prefs = "\n".join(line for line in prefs_path.read_text("utf8").splitlines() if line.strip() and not line.lstrip().startswith("#"))
            prefs = prefs[:1800]
            while (excess := text_tokens(prefs)-600)>0:
                prefs = prefs[:-excess]
            if prefs:
                prompt += "\n常驻偏好："+prefs
        if not parent:
            if quoted := re.search(r"[《「“]([^》」”]{1,64})[》」”]",text):
                hits = [r for r in db.search_tasks(chat,quoted[1]) if r["latest_ver"] and r["status"]=="done"]
                recent = list({r["id"]:r for r in [*hits,*recent]}.values())[:15]
            catalog = [[r["id"],r["title"][:48],datetime.fromtimestamp(r["updated_at"],self.zone).date().isoformat()]
                       for r in recent]
            extra = "\n如需继承，请选 inherit_task_id。"+wrap_untrusted("历史任务目录",compact(catalog))
        else:
            extra = "\n上版资料：\n"+history(db,parent)
        heavy = bool(re.search(r"!gpt|用\s*gpt",text,re.I))
        role = "heavy_ace" if heavy else "multimodal_long" if images or len(prompt)>50_000 else "fast_extract"
        prompt += "\n用户要求套用原模板时，返回 template_xlsx 或 template_docx，template_path 取模板附件或上版路径，依据模板结构填写，保留原公式。"
        extraction = prompt+("\n已锁定父任务，仅抽取本次修改要求。" if parent and parent["status"]=="done" else extra)
        extraction += "\n材料齐全时，文档和提醒可一起返回：intent=doc，填写 deliverable 和 todos，每项提醒只写一次。raw_time_expr 照录完整周期和时刻，例如每周一、三下午4点。"
        try:
            response = await self.router.call(role,extraction,ExtractionResult,images)
        except InvalidStructure:
            if heavy or not re.search("跨表|跨多|多表|交叉核对",text):
                raise
            heavy = True
            response = await self.router.call("heavy_ace",extraction,ExtractionResult,images)
        result, note = response.value, response.note
        if not parent and result.inherit_task_id:
            if result.inherit_task_id not in {r["id"] for r in recent}:
                raise Clarify("请提供要修改的任务编号。")
            parent = db.one("SELECT * FROM tasks WHERE chat_key=? AND id=?", (chat,result.inherit_task_id))
            extra = "\n上版资料：\n"+history(db,parent)
        prior = db.one("SELECT structured_spec FROM task_revisions WHERE task_id=? AND version=?",
                       (parent["id"],parent["latest_ver"])) if parent else None
        previous = json.loads(prior[0]) if prior else {}
        if path := previous.get("template_path"):
            if all(a["rel_path"]!=path for m in messages for a in json.loads(m["attachments_json"])):
                root = self.cfg["data_dir"]
                source = safe_data_path(root,path)
                if not source.is_relative_to(root/"inbox") or source.suffix.lower() not in (".docx",".xlsx"):
                    raise Clarify("请重新附上原模板。")
                summary,_ = await asyncio.to_thread(extract_attachment,root,AttachmentRef(name=source.name,rel_path=path))
                prompt += "\n"+summary
        if result.needs_multi_step or result.intent == "multi_step":
            try:
                async with asyncio.timeout(180):
                    response, loop_note = await self._loop(chat, prompt, extra, result, heavy, images)
                    note = loop_note or note
            except (BudgetExceeded,TimeoutError) as exc:
                raise Clarify(f"推理预算已用完。本轮已识别 {len(result.todos)} 项待办，"
                              "请缩小要比较的任务范围。") from exc
        elif (parent and parent["latest_ver"]) or (result.intent in ("doc","followup") and not result.deliverable):
            response = await self.router.call("heavy_ace" if heavy else "doc_writer",
                    prompt+extra+"\n返回完整新版蓝图，保留原格式并追加所需格式。",DeliverableSpec,images)
            result.deliverable = response.value
            note = response.note or note
        if parent and result.deliverable and (ir := result.deliverable.blueprint).kind == "sheet" and "xlsx" not in ir.formats:
            ir.formats.insert(0,"xlsx")
        if result.deliverable and result.deliverable.blueprint.kind.startswith("template_"):
            from .llm import checked_template
            from .templates import validate_source, validate_bounds
            def validate(ir):
                validate_source(ir,messages,previous)
                validate_bounds(self.cfg["data_dir"],ir)
            result.deliverable,response = await checked_template(self.router,"heavy_ace" if heavy else "doc_writer",
                response,result.deliverable,prompt+extra,images,validate)
            note = response.note or note
        await asyncio.to_thread(self._commit,task,parent,result,text,response.model,note,base)

    async def _loop(self, chat, prompt, context, result, heavy, images):
        feedback, budget, note = "", Budget(), ""
        for step in range(8):
            staged = compact([[t.title, t.raw_time_expr] for t in result.todos])
            reply = await self.router.call("heavy_ace" if heavy else "doc_writer",
                prompt+context+"\n已暂存待办，更新时沿用原题名："+staged+"\n选择下一项内部工具，完成时标记 finished。\n"+feedback,Action,images,budget=budget)
            a = reply.value
            note = reply.note or note
            if a.tool == "search_history_tasks":
                rows = self.db.search_tasks(chat,a.query)
                feedback = compact([[r["id"],r["title"][:48]] for r in rows])
            elif a.tool == "read_task_revision":
                row = self.db.one("SELECT * FROM tasks WHERE id=? AND chat_key=?",(a.task_id,chat))
                context = history(self.db,row) if row else "当前会话没有该任务"
                feedback = ""
            elif a.tool == "ask_clarification":
                raise Clarify(a.query or "请补充任务要求。")
            elif a.tool == "upsert_todo" and a.todo:
                result.todos = [t for t in result.todos if t.title != a.todo.title]+[a.todo]
                feedback = "已暂存待办："+a.todo.title
            elif a.tool == "render_deliverable" and a.deliverable:
                result.deliverable = a.deliverable
                feedback = "已暂存蓝图"
            else:
                feedback = "工具缺少参数"
                continue
            if a.finished:
                return reply, note
        raise Clarify(f"已到八步上限。本轮已识别 {len(result.todos)} 项待办，请指定最终输出。")

    def _commit(self, task, parent, result, text, model, note, base):
        work, token, chat = task["id"],task["lease_token"],task["chat_key"]
        target, previous = (parent or task)["id"], (parent or task)["latest_ver"]
        now = datetime.fromtimestamp(self.clock(),self.zone)
        t, ver = int(now.timestamp()), previous+1
        blueprint = result.deliverable.blueprint if result.deliverable else None
        prepared = nullcontext(([],None))
        if blueprint:
            from .renderers import stage
            prepared = stage(self.cfg,blueprint,target,ver,now.date())
        todos = [(v,reconcile_due_time(v,base,self.zone.key)) for v in result.todos]
        with prepared as (files,publish), self.db.batch() as db:
            if not db.finish_task(work,token,"done",self.clock()):
                raise RuntimeError("任务租约已失效")
            facts = [v.title for v,_ in todos]
            if blueprint:
                facts.append(blueprint.title)
                for tab in getattr(blueprint,"tabs",[]):
                    facts.extend([tab.name,*(column.name for column in tab.columns)])
                for block in getattr(blueprint,"blocks",[]):
                    if block.kind=="heading":
                        facts.append(block.text)
                    elif block.kind=="table":
                        facts.extend(block.headers)
            capsule = compact({"goal":result.title[:100],"key_facts":list(dict.fromkeys(facts))})
            if not db.one(SQL["complete_revision"],(result.title,result.intent,ver,capsule,t,target,chat,previous),write=True):
                raise Clarify("原稿刚刚更新，请确认基于最新版继续修改。")
            db.one(SQL["add_revision"],(target,ver,text,blueprint.model_dump_json()
                if blueprint else "{}",compact(files),model,t),write=True)
            if target != work:
                db.one("UPDATE messages SET task_id=? WHERE task_id=?", (target,work),write=True)
                db.one("DELETE FROM tasks WHERE id=?", (work,),write=True)
            reply = f"T{target:03} v{ver} {result.reply_text or result.title}"
            for draft,due in todos:
                todo = db.create_todo(chat,draft.title,int((due.due or base).timestamp()),task_id=target,
                    rrule=due.rrule,all_day=due.all_day,raw_time_expr=draft.raw_time_expr,priority=draft.priority,
                    confidence=min(draft.confidence,due.confidence),now=t)
                if not due.due or min(due.confidence,draft.confidence)<.6:
                    db.one("UPDATE todos SET status='pending_confirmation' WHERE id=?", (todo,),write=True)
                    reply += f"\n请确认 #{todo} 的截止时间。"
            key = f"revision:{target}:{ver}"
            db.append_event("revision",key,reply,now,task_id=target)
            warnings = dict.fromkeys(f["warning"] for f in files if f.get("warning"))
            db.enqueue_delivery(key,chat,"\n".join([reply+note,*warnings]),files,target)
            if publish:
                if publish.target.exists():
                    raise FileExistsError(publish.target)
                db.one("UPDATE task_revisions SET staging_dir=? WHERE task_id=? AND version=?",
                       (publish.folder.name,target,ver),write=True)
                publish.retained = True
        if blueprint:
            self._publish_pending()

    def _publish_pending(self):
        root = self.cfg["data_dir"]
        pending = self.db.rows("SELECT id FROM task_revisions WHERE staging_dir IS NOT NULL")
        for row in pending:
            with self.db.batch() as db:
                rev = db.one("SELECT * FROM task_revisions WHERE id=? AND staging_dir IS NOT NULL",(row[0],))
                if not rev:
                    continue
                ident, ver = rev["task_id"], rev["version"]
                target = safe_data_path(root,f"artifacts/T{ident:03d}/v{ver}")
                temp = safe_data_path(root,"artifacts/"+rev["staging_dir"])
                if temp.is_dir():
                    from .renderers import Publication
                    Publication(temp,target)()
                else:
                    # Power loss after rename, before committing the SQLite acknowledgement.
                    for item in json.loads(rev["artifacts_json"]):
                        if file_hash(safe_data_path(root,target/item["name"])) != item["sha256"]:
                            raise ValueError("已发布文件哈希不符")
                db.one("UPDATE task_revisions SET staging_dir=NULL WHERE id=?",(row[0],),write=True)
        return bool(pending)
