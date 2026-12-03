"""Reconcile the exported board and the last 24 hours of operational metadata."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from accounting import atomic, budget_summary, local_day, locked, rows, settings
from board_data import TAGS, dashboard, normalize_status
from shadow_backups import inventory


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else None
    except (TypeError,ValueError):
        return None


def board_summary(file, now, stale_days, labels=TAGS):
    accepted = "已验收" if "已验收" in labels else labels[-1]
    try:
        exported = json.loads(file.read_bytes())
        cards = exported.get("tasks",exported.get("cards")) if isinstance(exported,dict) else exported
        if not isinstance(cards,list):
            return "unknown", None
    except (OSError,ValueError):
        return "unknown", None
    findings = {"done_without_receipt":[], "tag_conflict":[], "stale_running":[]}
    metadata = []
    for card in cards:
        if not isinstance(card,dict):
            continue
        tags = card.get("tags") or []
        if not isinstance(tags,list) or not all(isinstance(t,str) for t in tags):
            continue
        selected = [tag for tag in labels if tag in tags]
        status = normalize_status(card.get("status") or card.get("column"))
        ident = card.get("id")
        child = card.get("parentId") or card.get("parent_id") or card.get("parentTaskId") or card.get("parent_task_id") or card.get("kind")=="subtask"
        receipt = card.get("acceptanceReceipt") or card.get("acceptance_receipt") or card.get("receipt") or card.get("acceptanceSummary") or card.get("acceptance_summary")
        has_receipt = isinstance(receipt,str) and bool(receipt.strip())
        anomalies = []
        if status=="done" and not child and (accepted not in selected or not has_receipt):
            anomalies.append("done_without_receipt")
        if len(selected)>1 or (not child and status=="done" and any(tag != accepted for tag in selected)):
            anomalies.append("tag_conflict")
        updated = timestamp(card.get("updatedAt") or card.get("updated_at"))
        if status=="running" and updated and updated < now-timedelta(days=stale_days):
            anomalies.append("stale_running")
        for anomaly in anomalies:
            findings[anomaly].append(ident)
        metadata.append(dict(id=ident, title=card.get("title") or card.get("subject"), status=status, tags=selected,
                             kind="subtask" if child else "parent", hasReceipt=has_receipt,
                             updatedAt=updated.isoformat() if updated else "", anomalies=anomalies))
    return findings, metadata


def reconcile(home,cfg,now=None,snapshot=None,board_js=None):
    with locked(home):
        now = now if now is not None else datetime.now(timezone.utc)
        zone = cfg["budget"]["timezone"]
        start = now-timedelta(hours=24)

        def recent_row(row):
            at=timestamp(row.get("at"))
            return at and start <= at <= now

        today = local_day(now,zone)
        recent, trend, holds = [], [], {}
        for offset in range(6, -1, -1):
            day = today - timedelta(days=offset)
            events = list(rows(home, day))
            trend.append(dict(day=day.isoformat(), **budget_summary(events, holds)))
            recent.extend(row for row in events if recent_row(row))
        runs=[{k:row.get(k) for k in ("run_id","exit_code","timed_out","ok")}
              for row in recent if row.get("kind")=="external-settle"]
        board=cfg["board"]
        findings, cards = board_summary(snapshot or home/board.get("snapshotPath","board-snapshot.json"),
                                        now, board.get("staleDays",3), board.get("acceptanceTags") or TAGS)
        snapshots = inventory(home)
        backup_bytes = sum(snap.size for snap in snapshots)
        report=dict(board=findings, runs=runs, guard_denials=sum(r.get("kind")=="guard-deny" for r in recent),
                    circuit_opens=sum(r.get("reason")=="circuit-open" for r in recent),
                    unpriced=budget_summary(recent)["unpriced"], backup_bytes=backup_bytes)
        begin,end=b"<!--auto:begin-->",b"<!--auto:end-->"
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
        prev = home/"handoff.md.prev"
        updated_at = now.timestamp() if new!=old else file.stat().st_mtime
        data = dashboard(home, cfg, now, (left+right).decode("utf-8-sig", "replace"), new,
                         updated_at, new!=old or prev.exists(), cards, recent, recent_row, report, trend, snapshots)
        script = "window.DSH_BOARD_DATA = " + json.dumps(data, ensure_ascii=True, allow_nan=False) + ";\n"
        if new!=old:
            atomic(prev,old)
            atomic(file,new)
        atomic(board_js or home/"board-data.js", script.encode("utf-8"))
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--snapshot",type=Path)
    parser.add_argument("--board-js",type=Path)
    args=parser.parse_args()
    print(json.dumps(reconcile(*settings(),snapshot=args.snapshot,board_js=args.board_js),ensure_ascii=True))
