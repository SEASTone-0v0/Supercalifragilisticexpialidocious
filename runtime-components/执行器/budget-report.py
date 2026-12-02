import json
from datetime import datetime, timezone
from accounting import budget_summary, local_day, rows, settings


def main():
    home, cfg = settings()
    day = local_day(datetime.now(timezone.utc), cfg["budget"]["timezone"])
    totals = budget_summary(rows(home,day))
    return dict(day=day.isoformat(), dailyLimitCNY=cfg["budget"]["dailyLimitCNY"], **totals)


if __name__ == "__main__":
    print(json.dumps(main(),ensure_ascii=False))
