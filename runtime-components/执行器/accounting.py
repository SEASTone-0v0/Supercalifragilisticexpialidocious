"""Local calendar days and the daily event stream used by the Host and CLI."""
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools"))
from local_io import atomic, locked


def settings():
    home = Path(os.environ.get("DSH_CHIEF_HOME", Path.home()/".dsh-chief"))
    return home, json.loads((home/"config.json").read_text(encoding="utf-8-sig"))


def local_day(instant, zone):
    try:
        return instant.astimezone(ZoneInfo(zone)).date()
    except ZoneInfoNotFoundError:
        if os.name != "nt":
            raise
    # Standard Windows Python has no bundled tzdb. Windows ICU supplies IANA rules.
    import ctypes as c
    icu = c.CDLL("icu.dll")
    icu.ucal_open.restype = c.c_void_p
    status = c.c_int(0)
    calendar = icu.ucal_open(c.c_wchar_p(zone), -1, None, 1, c.byref(status))
    if not calendar or status.value > 0:
        raise ValueError("invalid timezone")
    handle = c.c_void_p(calendar)
    try:
        icu.ucal_setMillis(handle, c.c_double(instant.timestamp()*1000), c.byref(status))
        offset = sum(icu.ucal_get(handle, field, c.byref(status)) for field in (15, 16))
        if status.value > 0:
            raise ValueError("calendar conversion failed")
        return (instant.astimezone(timezone.utc) + timedelta(milliseconds=offset)).date()
    finally:
        icu.ucal_close(handle)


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


def budget_summary(events):
    total = 0
    holds = {}
    settled = set()
    unpriced = calls = 0
    for row in events:
        if row.get("kind") == "external-prehold":
            holds[row["run_id"]] = row["preholdCNY"]
        if row.get("kind") == "external-settle":
            settled.add(row.get("run_id"))
        if row.get("kind") in {"host-llm","host-llm-unpriced","external-settle"}:
            calls += 1
            if row.get("costCNY") is None:
                unpriced += 1
            else:
                total += row["costCNY"]
    pending = sum(value for key,value in holds.items() if key not in settled)
    return dict(calls=calls, costCNY=total, unpriced=unpriced, outstandingPreholdCNY=pending)
