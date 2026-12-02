import calendar, json, re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .db import SQL
from .schemas import QuickCommandOutcome

WEEK = "一二三四五六日"
DIGITS = "零一二三四五六七八九"
NUM = r"[\d零一二两三四五六七八九十]+"

def local(dt, zone):
    tz = ZoneInfo(zone)
    return dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=tz)

def build_14d_anchor_table(base_dt, tz_name):
    start = local(base_dt, tz_name).date()
    days = (start + timedelta(days=i) for i in range(14))
    return "\n".join(f"{d} (周{WEEK[d.weekday()]})" for d in days)

def number(s):
    if s.isdecimal():
        return int(s)
    s = s.replace("两", "二")
    if "十" in s:
        tens, units = s.split("十")
        return (DIGITS.index(tens) if tens else 1)*10 + (DIGITS.index(units) if units else 0)
    if len(s) != 1:
        raise ValueError("无效数字")
    return DIGITS.index(s)

@dataclass(frozen=True)
class DueTime:
    due: datetime | None = None
    all_day: bool = False
    confidence: float = 0

    rrule: str = ""

    @property
    def remind_at(self):
        if self.due:
            return int(self.due.timestamp()) - (0 if self.all_day else 900)

def _rule(s, base):
    day = base.replace(hour=0, minute=0, second=0, microsecond=0)
    if m := re.fullmatch(r"\+(\d+)([mhd])", s, re.I):
        unit = {"m": "minutes", "h": "hours", "d": "days"}[m[2].lower()]
        return DueTime(base + timedelta(**{unit: int(m[1])}), False, 1)
    if m := re.fullmatch(rf"(半|{NUM})(小时|分钟|天)后", s):
        n = .5 if m[1] == "半" else number(m[1])
        if m[2] == "天":
            return DueTime(day + timedelta(days=n), True, 1)
        return DueTime(base + timedelta(minutes=n * (60 if m[2] == "小时" else 1)), False, 1)
    s = re.sub(r"^(今|明)(早|晚)", lambda m: m[1]+"天"+m[2]+"上", s)
    if m := re.match(r"^(今天|明天|后天|大后天|昨天)", s):
        day += timedelta(days={"今天":0,"明天":1,"后天":2,"大后天":3,"昨天":-1}[m[0]])
    elif m := re.match(r"^(本|这|下)?(?:周|星期|礼拜)([一二三四五六日天])", s):
        delta = WEEK.index(m[2].replace("天","日")) - day.weekday()
        day += timedelta(days=delta % 7 if not m[1] else delta + 7*(m[1] == "下"))
    elif m := re.match(r"^(今年|明年)?(\d{1,2})月(\d{1,2})[日号]?",s):
        month_day = int(m[2]),int(m[3])
        year = day.year + (m[1]=="明年" or not m[1] and month_day < (day.month,day.day))
        day = day.replace(year=year,month=month_day[0],day=month_day[1])
    elif m := re.match(rf"^(本月|这个月|下个月|下月|本月底|月底)(?:({NUM})[号日]|底)?", s):
        month = day.month - 1 + int(m[1].startswith("下"))
        year, month = day.year + month // 12, month % 12 + 1
        if not m[2] and not m[0].endswith("底"):
            return DueTime()
        day = day.replace(year=year, month=month, day=number(m[2]) if m[2] else calendar.monthrange(year,month)[1])
    if m:
        s = s[m.end():]
        if not s:
            return DueTime(day, True, 1)
    if s.endswith("下班前") and s.removesuffix("下班前") in ("", "晚上", "下午"):
        return DueTime(day.replace(hour=18), False, .9)
    periods = {"早上":(9,30),"上午":(9,30),"中午":(12,0),"下午":(15,0),"晚上":(20,0)}
    if s in periods:
        h, minute = periods[s]
        return DueTime(day.replace(hour=h,minute=minute),False,.9)
    clock = re.fullmatch(rf"(早上|上午|下午|晚上|中午|凌晨)?({NUM})(?:[:：](\d{{2}})|[点时](半|一刻|三刻|{NUM}分?)?)", s)
    if clock:
        period, h, minutes, suffix = clock.groups()
        h = number(h)
        if period in ("下午","晚上","中午") and h < 12 and (period != "中午" or h < 6):
            h += 12
        if period in ("凌晨","晚上") and clock[2] in ("12","十二"):
            day += timedelta(days=period == "晚上")
            h = 0
        fractions = {"半":30,"一刻":15,"三刻":45}
        minute = fractions[suffix] if suffix in fractions else number((suffix or minutes or "0").rstrip("分"))
        return DueTime(day.replace(hour=h, minute=minute), False, 1)

def recurring(s, base):
    from dateutil.rrule import rrulestr
    days = r"[一二三四五六日天]"
    pattern = rf"每天|每日|每个工作日|工作日|每(两周周|周)({days}(?:[、,，和](?:周)?{days})*)|每月(月底|最后一天|{NUM}[日号])"
    if not (m := re.match(pattern, s)):
        return
    if m[3]:
        n = -1 if m[3] in ("月底","最后一天") else number(m[3][:-1])
        if n != -1 and not 1 <= n <= 31:
            raise ValueError("月份日期无效")
        rule = f"FREQ=MONTHLY;BYMONTHDAY={-1 if n == 31 else n}"
    elif m[2]:
        codes = "MO TU WE TH FR SA SU".split()
        weekdays = [codes[WEEK.index(d.replace("天","日"))] for d in re.findall(days,m[2])]
        rule = "FREQ=WEEKLY;" + ("INTERVAL=2;" if m[1]=="两周周" else "") + "BYDAY="+",".join(weekdays)
    elif "工作日" in m[0]:
        rule = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    else:
        rule = "FREQ=DAILY"
    clock = re.match(rf"(早上|上午|下午|晚上|中午|凌晨)?{NUM}(?:[:：]\d{{2}}|[点时](?:半|一刻|三刻|{NUM}分?)?)",s[m.end():])
    anchor = _rule(clock[0],base).due if clock else base.replace(hour=0, minute=0, second=0, microsecond=0)
    if clock:
        rule += f";BYHOUR={anchor.hour};BYMINUTE={anchor.minute};BYSECOND=0"
    first = rrulestr(rule.replace(";INTERVAL=2",""),dtstart=anchor).after(base if clock else anchor, inc=not clock)
    return DueTime(first,not clock,1,rule) if first is not None else DueTime()

def parse_time(expr, base_dt, tz_name, *, fallback=True):
    base = local(base_dt, tz_name)
    s = re.sub(r"\s+", "", expr)
    if not s or re.fullmatch(r"[+-]?\d*\.\d+",s) or s in ("抽空","过几天","有空","改天","晚点"):
        return DueTime()
    try:
        result = recurring(s, base) or _rule(s, base)
        if result is not None or not fallback:
            return result or DueTime()
        import dateparser
        dt = dateparser.parse(expr, languages=["zh"], settings={"RELATIVE_BASE": base.replace(tzinfo=None),
                              "TIMEZONE":tz_name, "PREFER_DATES_FROM":"future"})
        if dt and base-timedelta(days=1) <= local(dt,tz_name) <= base+timedelta(days=400):
            all_day = not re.search(r"[:：点时分秒]", s)
            dt = local(dt, tz_name)
            return DueTime(dt.replace(hour=0, minute=0, second=0) if all_day else dt, all_day, .7)
    except (ValueError, OverflowError):
        pass
    return DueTime()

def reconcile_due_time(draft, base_dt, tz_name):
    rule = parse_time(draft.raw_time_expr, base_dt, tz_name)
    return rule if rule.due or not draft.due_iso else DueTime(local(draft.due_iso,tz_name),draft.all_day,min(.5,draft.confidence))

def try_handle_quick_command(db, cfg, chat_key, text, now_dt):
    text = text.strip()
    now = local(now_dt, cfg["app"]["timezone"])
    if text in ("待办", "今天"):
        start = now.replace(hour=0,minute=0,second=0,microsecond=0)
        bounds = (int(start.timestamp()), int((start+timedelta(days=1)).timestamp()))
        today = text == "今天"
        clause = " AND due_at>=? AND due_at<?" if today else ""
        rows = db.rows("SELECT * FROM todos WHERE chat_key=? AND status IN ('open','pending_confirmation')"+clause+" ORDER BY due_at,id",
                       (chat_key,*bounds) if today else (chat_key,))
        lines = [f"[#{r['id']}] {r['title']}" + (' [待确认时间]' if r['status']=='pending_confirmation' else '') for r in rows]
        if today:
            for r in db.rows(SQL["daily_artifacts"], (chat_key,*bounds)):
                lines.extend(a["name"] for a in json.loads(r[0]))
        return QuickCommandOutcome(handled=True, reply_text=text+"："+("\n".join(lines) or "暂无记录"))
    match = re.fullmatch(r"#(\d+)\s+(.+)", text) or re.fullmatch(r"(完成|取消|推迟)\s+#(\d+)(?:\s+(.+))?", text)
    if not match:
        return QuickCommandOutcome(handled=False)
    if match.lastindex == 2 and match[1].isdigit():
        ident, action = match[1], match[2]
    else:
        ident, action = match[2], match[3] if match[1] == "推迟" else match[1]
    if len(ident) > 18:
        return QuickCommandOutcome(handled=True, reply_text="待办编号无效")
    status = {"ok":"done","完成":"done","取消":"cancelled"}.get((action or "").lower(), "open")
    parsed = parse_time(action or "", now, cfg["app"]["timezone"], fallback=False) if status == "open" else None
    if parsed and not parsed.due:
        if text.startswith("#") and not db.get_todo(chat_key,int(ident)):
            return QuickCommandOutcome(handled=False)
        return QuickCommandOutcome(handled=True, reply_text="请补充明确的改期时间")
    row = db.update_todo(chat_key, int(ident), status, int(now.timestamp()), parsed, action, now)
    label = {"open":"已改期","done":"✅ 已完成","cancelled":"已取消"}[status]
    reply = f"{label} [#{ident}] {row['title']}" if row else f"[#{ident}] 没有可操作的待办"
    if row and row["rrule"] and status=="done":
        following = datetime.fromtimestamp(row["due_at"],now.tzinfo)
        reply = f"✅ 已完成本期 [#{ident}] {row['title']}，已自动顺延至下一期 {following:%Y-%m-%d %H:%M}"
    if row and parsed:
        reply += " " + parsed.due.strftime("%Y-%m-%d" if parsed.all_day else "%Y-%m-%d %H:%M")
    return QuickCommandOutcome(handled=True, reply_text=reply, changed=bool(row))
