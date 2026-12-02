"""Reconcile the exported board and the last 24 hours of operational metadata."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import stat
from pathlib import Path
from accounting import atomic, budget_summary, local_day, locked, rows, settings


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else None
    except (TypeError,ValueError):
        return None


def board_summary(file, now, stale_days):
    try:
        exported = json.loads(file.read_bytes())
        cards = exported.get("tasks",exported.get("cards")) if isinstance(exported,dict) else exported
        if not isinstance(cards,list):
            return "unknown"
    except (OSError,ValueError):
        return "unknown"
    findings = {"done_without_receipt":[], "tag_conflict":[], "stale_running":[]}
    states = {"待验收","返工","待决策","已验收"}
    for card in cards:
        if not isinstance(card,dict):
            continue
        tags = card.get("tags") or []
        if not isinstance(tags,list) or not all(isinstance(t,str) for t in tags):
            continue
        selected = states.intersection(tags)
        status = card.get("status",card.get("column"))
        ident = card.get("id")
        child = card.get("parentId") or card.get("parent_id") or card.get("parentTaskId") or card.get("parent_task_id") or card.get("kind")=="subtask"
        receipt = card.get("acceptanceReceipt") or card.get("acceptance_receipt") or card.get("receipt") or card.get("acceptanceSummary") or card.get("acceptance_summary")
        if status=="done" and not child and ("已验收" not in selected or not isinstance(receipt,str) or not receipt.strip()):
            findings["done_without_receipt"].append(ident)
        if len(selected)>1 or (not child and status=="done" and selected-{"已验收"}):
            findings["tag_conflict"].append(ident)
        updated = timestamp(card.get("updatedAt") or card.get("updated_at"))
        if status=="running" and updated and updated < now-timedelta(days=stale_days):
            findings["stale_running"].append(ident)
    return findings


def reconcile(home,cfg,now,snapshot=None):
    zone=cfg["budget"]["timezone"]
    start=now-timedelta(hours=24)
    first,last=local_day(start,zone),local_day(now,zone)
    recent=[]
    for i in range((last-first).days+1):
        for row in rows(home,first+timedelta(days=i)):
            at=timestamp(row.get("at"))
            if at and start <= at <= now:
                recent.append(row)
    runs=[{k:row.get(k) for k in ("run_id","exit_code","timed_out","ok")}
          for row in recent if row.get("kind")=="external-settle"]
    board=cfg["board"]
    backup_bytes=0
    for file in (home/"backups").rglob("*"):
        try:
            info=file.stat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            backup_bytes+=info.st_size
    report=dict(board=board_summary(snapshot or home/board.get("snapshotPath","board-snapshot.json"),now,board.get("staleDays",3)),
                runs=runs,guard_denials=sum(r.get("kind")=="guard-deny" for r in recent),
                circuit_opens=sum(r.get("reason")=="circuit-open" for r in recent),
                unpriced=budget_summary(recent)["unpriced"], backup_bytes=backup_bytes)
    begin,end=b"<!--auto:begin-->",b"<!--auto:end-->"
    with locked(home):
        file=home/"handoff.md"
        old=file.read_bytes()
        if old.count(begin)!=1 or old.count(end)!=1 or old.index(begin)>old.index(end):
            raise ValueError("handoff requires one ordered auto block")
        left,_,rest=old.partition(begin)
        _,_,right=rest.partition(end)
        nl=b"\r\n" if b"\r\n" in rest else b"\n"
        summary=dict(report,runs=len(runs))
        if isinstance(report["board"],dict):
            summary["board"]={k:len(v) for k,v in report["board"].items()}
        block=json.dumps(summary,ensure_ascii=False).encode()
        new=left+begin+nl+block+nl+end+right
        if new!=old:
            atomic(home/"handoff.md.prev",old)
            atomic(file,new)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--snapshot",type=Path)
    args=parser.parse_args()
    print(json.dumps(reconcile(*settings(),datetime.now(timezone.utc),args.snapshot),ensure_ascii=True))
