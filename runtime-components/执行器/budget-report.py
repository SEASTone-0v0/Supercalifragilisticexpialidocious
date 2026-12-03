import json
from datetime import datetime, timedelta, timezone
from accounting import budget_summary, local_day, rows, settings


def main():
    home, cfg = settings()
    day = local_day(datetime.now(timezone.utc), cfg["budget"]["timezone"])
    holds = {}
    for offset in range(6, -1, -1):
        totals = budget_summary(rows(home, day-timedelta(days=offset)), holds)
    return dict(day=day.isoformat(), dailyLimitCNY=cfg["budget"]["dailyLimitCNY"], **totals)


if __name__ == "__main__":
    print(json.dumps(main(),ensure_ascii=False))
