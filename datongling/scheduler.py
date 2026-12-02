import asyncio, json, logging, time
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .db import SQL
from .recurrence.rules import next_occurrence, recurrence

REMINDER_WINDOW = 2 * 60 * 60

def guarded_loop(step):
    async def run(*args):
        while True:
            try:
                await step(*args)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger("datongling").exception("后台循环暂时失败")
                await asyncio.sleep(2)
    return run

class DeliveryRejected(RuntimeError):
    pass

class AmbiguousDeliveryError(Exception):
    """The peer may already have accepted part or all of this delivery."""

class Scheduler:
    def __init__(self, db, cfg, adapters, now_fn=time.time):
        self.db, self.cfg, self.adapters, self.now = db, cfg, adapters, now_fn
        self.zone = ZoneInfo(cfg["app"]["timezone"])
        self.last_tick = float("-inf")
        self.tick_lock = asyncio.Lock()
        self.startup_backup_checked = False

    def tick(self):
        now = int(self.now())
        self.last_tick = now
        dt = datetime.fromtimestamp(now, self.zone)
        with self.db.batch() as db:
            db.one(SQL["expire_waiting"], (now, now),write=True)
            for r in db.rows(SQL["ready_reminders"], (now,)):
                age = now - r["due_at"]
                stage = 4 if age > REMINDER_WINDOW else 3 if age >= 1800 and r["priority"] == "high" else 2 if age >= 0 else 1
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

            midnight = dt.replace(hour=0,minute=0,second=0,microsecond=0)
            for row in db.rows("SELECT * FROM todos WHERE rrule!='' AND status='open' AND due_at<?",(midnight.timestamp(),)):
                if not row["all_day"] and now-row["due_at"] <= REMINDER_WINDOW:
                    continue  # The usual reminder path still handles a due time just before midnight.
                rule, due, all_day = recurrence(row, self.zone)
                following = next_occurrence(rule, due, all_day, dt)
                latest = rule.before(dt, inc=True) if not all_day else None
                key = f"roll:{row['id']}:{row['seq']}"
                label = f"漏期提醒 #{row['id']} {row['title']}"
                if latest is not None and latest > due and now-latest.timestamp() <= REMINDER_WINDOW:
                    label = f"【补发原定 {latest:%H:%M} 提醒】到点提醒 #{row['id']} {row['title']}"
                    key += ":catchup"
                else:
                    label += "，已顺延" if following is not None else "，周期已结束"
                db.enqueue_delivery(key,row["chat_key"],label,task_id=row["task_id"])
                if following is None:
                    db.one("""UPDATE todos SET status='done',rrule='',rrule_due_at=NULL,rrule_all_day=NULL,
                              seq=seq+1,updated_at=?,completed_at=? WHERE id=?""", (now,now,row["id"]),write=True)
                else:
                    db.one("""UPDATE todos SET rrule_anchor_at=coalesce(rrule_anchor_at,due_at),rrule_due_at=NULL,
                              rrule_all_day=NULL,due_at=?,remind_at=?,all_day=?,seq=seq+1,updated_at=?,notified_stage=0
                              WHERE id=?""", (following,following-(0 if all_day else 900),all_day,now,row["id"]),write=True)

        evening = datetime.combine(dt.date(),datetime.strptime(self.cfg["briefing"]["evening"],"%H:%M").time(),self.zone)
        if not self.startup_backup_checked or 0 <= now-evening.timestamp() < 7200:
            self.db.daily_maintenance(dt)
            self.startup_backup_checked = True

    def digest(self, db, kind, dt):
        midnight = dt.replace(hour=0,minute=0,second=0,microsecond=0)
        lo, hi, end = (int((midnight+timedelta(days=i)).timestamp()) for i in range(3))
        evening = kind == "evening"
        groups = defaultdict(list)
        for r in db.rows(SQL["briefing_todos"], (end,lo,hi)):
            label = ("[待确认时间]" if r["status"]=="pending_confirmation" else "已完成" if r["status"]=="done" else "明日" if r["due_at"]>=hi else
                     "逾期" if r["due_at"]<(lo if r["all_day"] else dt.timestamp()) else "今日")
            if evening or label in ("今日","逾期","[待确认时间]"):
                groups[r["chat_key"]].append(f"{label} #{r['id']} {r['title']}")
        if evening:
            for r in db.rows(SQL["briefing_artifacts"],(lo,hi)):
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
        except asyncio.CancelledError:
            self.db.finish_delivery(row["dedupe_key"], row["attempts"], "unknown", json.dumps(receipt), self.now())
            raise
        except (ConnectionError,DeliveryRejected):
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

    async def tick_if_due(self):
        async with self.tick_lock:
            if self.now()-self.last_tick >= 30:
                await asyncio.to_thread(self.tick)

    @guarded_loop
    async def run(self):
        await self.tick_if_due()
        await asyncio.sleep(30)

    @guarded_loop
    async def outbox(self):
        await self.tick_if_due()
        if not await self.deliver():
            await asyncio.sleep(1)
