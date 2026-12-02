import re
from datetime import UTC, datetime

from dateutil.rrule import rrulestr
from icalendar import vRecur


def scheduled_occurrence(row, zone):
    due = row["rrule_due_at"] if row["rrule_due_at"] is not None else row["due_at"]
    all_day = row["rrule_all_day"] if row["rrule_all_day"] is not None else row["all_day"]
    return datetime.fromtimestamp(due, zone), all_day


def recurrence(row, zone):
    anchor = row["rrule_anchor_at"] if row["rrule_anchor_at"] is not None else row["due_at"]
    start = datetime.fromtimestamp(anchor, zone)
    due, all_day = scheduled_occurrence(row, zone)
    spec = row["rrule"]
    if all_day and (until := re.search(r"(?<!\w)UNTIL=(\d{8})(?=;|$)", spec, re.IGNORECASE)):
        date = datetime.strptime(until[1], "%Y%m%d").replace(tzinfo=zone)
        spec = spec[:until.start(1)] + date.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ") + spec[until.end(1):]
    return rrulestr(spec, dtstart=start), due, all_day


def next_occurrence(rule, due, all_day, now):
    cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0) if all_day else now
    following = rule.after(max(due, cutoff), inc=bool(all_day and due < cutoff))
    return int(following.timestamp()) if following is not None else None


def project_recurrence(item, row, zone):
    due, all_day = scheduled_occurrence(row, zone)
    start = due.date() if all_day else due
    spec = vRecur.from_ical(row["rrule"])
    if "COUNT" in spec and row["rrule_anchor_at"] is not None:
        rule, _, _ = recurrence(row, zone)
        anchor = datetime.fromtimestamp(row["rrule_anchor_at"], zone)
        consumed = len(rule.between(anchor, due, inc=True)) - 1
        spec["COUNT"][0] -= max(0, consumed)
    item.add("dtstart", start)
    item.add("rrule", spec)
    if row["rrule_due_at"] is not None:
        moved = datetime.fromtimestamp(row["due_at"], zone)
        replacement = moved.date() if row["all_day"] else moved
        if replacement != start:
            item.add("exdate", start)
            item.add("rdate", replacement)
