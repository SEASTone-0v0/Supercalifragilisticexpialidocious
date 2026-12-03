"""Local calendar days and the daily event stream used by the Host and CLI."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools"))
from local_io import atomic, local_time, locked


def settings():
    home = Path(os.environ.get("DSH_CHIEF_HOME", Path.home()/".dsh-chief"))
    return home, json.loads((home/"config.json").read_text(encoding="utf-8-sig"))


def local_day(instant, zone):
    return local_time(instant, zone).date()


def append_event(home, zone, event):
    now = datetime.now(timezone.utc)
    dest = home/"logs"/(local_day(now,zone).isoformat()+".jsonl")
    with locked(home):
        dest.parent.mkdir(exist_ok=True)
        with dest.open("ab") as stream:
            stream.write((json.dumps(dict(at=now.isoformat(), **event))+"\n").encode())


def rows(home, day):
    yield from jsonl(home/"logs"/(day.isoformat()+".jsonl"))


def jsonl(file):
    if file.exists():
        with file.open(encoding="utf-8-sig") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row,dict):
                    yield row


def budget_summary(events, holds=None):
    total = 0
    if holds is None:
        holds = {}
    settled = set()
    unpriced = calls = 0
    for row in events:
        if row.get("kind") == "external-prehold":
            ident, value = row.get("run_id"), row.get("preholdCNY")
            if isinstance(ident, str) and ident and type(value) in (int, float):
                holds[ident] = value
        if row.get("kind") == "external-settle":
            if isinstance(row.get("run_id"), str):
                settled.add(row["run_id"])
        if row.get("kind") in {"host-llm","host-llm-unpriced","external-settle"}:
            calls += 1
            if row.get("costCNY") is None:
                unpriced += 1
            else:
                total += row["costCNY"]
    for key in settled:
        holds.pop(key, None)
    pending = sum(holds.values())
    return dict(calls=calls, costCNY=total, unpriced=unpriced, outstandingPreholdCNY=pending)
