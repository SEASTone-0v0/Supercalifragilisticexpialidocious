import asyncio
import json
import time
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

class AmbiguousDeliveryError(Exception):
    """The peer may already have accepted part or all of this delivery."""

class Scheduler:
    def __init__(self, db, cfg, adapters, now_fn=time.time):
        self.db, self.cfg, self.adapters, self.now = db, cfg, adapters, now_fn
        self.zone = ZoneInfo(cfg["app"]["timezone"])
        self.last_tick = float("-inf")

    def tick(self):
        now = int(self.now())
        self.last_tick = now
        dt = datetime.fromtimestamp(now, self.zone)
        with self.db.batch() as db:
            db.one("""UPDATE tasks SET status='cancelled',updated_at=?
                WHERE status='waiting_user' AND expires_at<=?""", (now, now),write=True)
            for r in db.rows("""SELECT * FROM todos WHERE status='open' AND all_day=0 AND
                    remind_at<=? AND notified_stage<4""", (now,)):
                age = now - r["due_at"]
                stage = 4 if age > 7200 else 3 if age >= 1800 and r["priority"] == "high" else 2 if age >= 0 else 1
                if stage < r["notified_stage"]:
                    continue
                prefix = f"rem:todo{r['id']}:seq{r['seq']}:stage"
                if stage > r["notified_stage"]:
                    db.one("UPDATE todos SET notified_stage=? WHERE id=?", (stage,r["id"]),write=True)
                    db.one("UPDATE deliveries SET status='superseded' WHERE status='pending' AND dedupe_key GLOB ?", (prefix+"*",),write=True)
                if stage < 4:
                    scheduled = r["due_at"] + (-900, 0, 1800)[stage-1]
                    label = ("即将到期", "到点提醒", "高优先级逾期")[stage-1]
                    if now - scheduled >= 30:
                        label = f"【补发原定 {datetime.fromtimestamp(scheduled,self.zone):%H:%M} 提醒】" + label
                    body, key = f"{label} #{r['id']} {r['title']}", prefix+str(stage)
                    if stage > r["notified_stage"]:
                        db.enqueue_delivery(key,r["chat_key"],body,task_id=r["task_id"])
                    else:
                        db.one("UPDATE deliveries SET text_body=? WHERE dedupe_key=? AND status='pending' AND text_body!=?",(body,key,body),write=True)
            for kind, hour in self.cfg["briefing"].items():
                start = datetime.combine(dt.date(), datetime.strptime(hour,"%H:%M").time(), self.zone)
                if 0 <= now-start.timestamp() < 120*60:
                    self.digest(db,kind,dt)

    def digest(self, db, kind, dt):
        midnight = dt.replace(hour=0,minute=0,second=0,microsecond=0)
        lo, hi, end = (int((midnight+timedelta(days=i)).timestamp()) for i in range(3))
        evening = kind == "evening"
        groups = defaultdict(list)
        for r in db.rows("""SELECT * FROM todos WHERE (status='open' AND due_at<?)
                OR (status='done' AND completed_at>=? AND completed_at<?) ORDER BY due_at,id""", (end,lo,hi)):
            label = ("已完成" if r["status"]=="done" else "明日" if r["due_at"]>=hi else
                     "逾期" if r["due_at"]<(lo if r["all_day"] else dt.timestamp()) else "今日")
            if evening or label in ("今日","逾期"):
                groups[r["chat_key"]].append(f"{label} #{r['id']} {r['title']}")
        if evening:
            for r in db.rows("""SELECT t.chat_key,t.title,r.artifacts_json FROM task_revisions r JOIN tasks t
                    ON t.id=r.task_id WHERE r.created_at>=? AND r.created_at<? AND r.staging_dir IS NULL""",(lo,hi)):
                groups[r[0]].extend(["办结 "+r[1], *(a["name"] for a in json.loads(r[2]))])
        for chat, items in groups.items():
            if evening and all(item.startswith("明日 #") for item in items):
                continue
            key = f"digest:{kind}:{dt.date()}:{chat}"
            body = ("晚报" if evening else "早报")+"\n"+"\n".join(items)
            if db.enqueue_delivery(key,chat,body) and evening:
                db.append_event("digest",key,body,dt)

    async def deliver(self):
        row = self.db.claim_delivery(self.now())
        if row is None:
            return False
        channel = row["chat_key"].split(":")[0]
        receipt, outcome = [], "sent"
        try:
            if channel not in ("web","cli"):
                if channel not in self.adapters:
                    raise ConnectionError("渠道未连接")
                async with asyncio.timeout(45):
                    receipt = await self.adapters[channel].send(row)
        except ConnectionError:
            outcome = "retry"
        except (FileNotFoundError, ValueError):
            outcome = "failed"
        except Exception:
            outcome = "unknown"
        with self.db.batch() as db:
            if db.finish_delivery(row["dedupe_key"],row["attempts"],outcome,json.dumps(receipt),self.now()):
                for msg in receipt:
                    db.record_reply(row["task_id"],str(msg))
        return True

    async def run(self):
        while True:
            self.tick()
            await asyncio.sleep(30)

    async def outbox(self):
        while True:
            if self.now()-self.last_tick >= 30:
                self.tick()
            if not await self.deliver():
                await asyncio.sleep(1)
