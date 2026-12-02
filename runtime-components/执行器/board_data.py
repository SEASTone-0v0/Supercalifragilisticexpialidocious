"""Build the static dashboard's metadata and redacted summaries."""
from collections import Counter
from datetime import datetime, timezone
import json
import re
import unicodedata

from accounting import jsonl


SECTIONS = {"活跃任务": "activeTasks", "待拍板": "pendingDecisions",
            "上轮摘要": "lastRoundSummary", "阻塞": "blockers"}
STATUSES = ("backlog", "todo", "running", "done", "failed")
TAGS = ("待验收", "返工", "待决策", "已验收")
LIMITS = {"identity": 768, "handoff": 2304, "habits": 2304, "index": 768}
ABSOLUTE_PATH = re.compile(r"""[a-z]:[/\\]|\\\\|(?<![\w:/\\])(?:~?/|\\(?=\w))""", re.I | re.ASCII)
INJECTION_READ_LIMIT = 65536


def read_text(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def injection_text(data):
    if len(data) > INJECTION_READ_LIMIT:
        data = data[:INJECTION_READ_LIMIT]
        data = data[:data.rfind(b"\n") + 1]
    try:
        return data.decode("utf-8-sig")
    except UnicodeError:
        return ""


def injection_file(path):
    try:
        with path.open("rb") as file:
            return injection_text(file.read(INJECTION_READ_LIMIT + 1)), path.stat().st_size
    except FileNotFoundError:
        return "", 0


def redactor(home, guard):
    terms = sorted({unicodedata.normalize("NFKC", value.strip())
                    for value in [*guard["sensitiveTerms"], *read_text(home/"denylist.txt").splitlines()]
                    if value.strip()}, key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, terms)), re.I) if terms else None
    folded = [term.casefold() for term in terms]

    def clean(text, limit=60):
        if not isinstance(text, str):
            return ""
        text = " ".join(unicodedata.normalize("NFKC", text).split())
        if match := ABSOLUTE_PATH.search(text):
            # A path may contain spaces. Drop the rest of the line after its start.
            text = text[:match.start()] + "<PATH>"
        if pattern:
            text = pattern.sub("[REDACTED]", text)
            if any(term in text.casefold() for term in folded):
                return "[REDACTED]"
        return text[:limit]

    return clean


def handoff_sections(manual, clean):
    sections = {key: [] for key in SECTIONS.values()}
    section = None
    for line in manual.splitlines():
        line = line.strip()
        if line.startswith("#"):
            heading = line[3:].partition("（")[0].strip()
            section = SECTIONS.get(heading) if line.startswith("## ") else None
        elif section and line and len(sections[section]) < 3:
            if text := clean(re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line)):
                sections[section].append(text)
    return sections


def board_data(cards, clean, stale_days):
    status_counts = dict.fromkeys(STATUSES, 0)
    tag_counts = dict.fromkeys(TAGS, 0)
    findings = {key: [] for key in ("done_without_receipt", "tag_conflict", "stale_running")}
    result = []
    used_ids = set()
    for i, card in enumerate(cards or (), 1):
        ident = str(card["id"])
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", ident) or clean(ident) != ident or ident in used_ids:
            ident = f"#{i}"
        used_ids.add(ident)
        status = card["status"] if card["status"] in STATUSES else "backlog"
        status_counts[status] += 1
        for tag in card["tags"]:
            tag_counts[tag] += 1
        for anomaly in card["anomalies"]:
            findings[anomaly].append(ident)
        result.append(dict(card, id=ident, title=clean(card["title"], 48), status=status))
    return dict(snapshotStatus="unknown" if cards is None else "ok", staleDays=stale_days,
                statusCounts=status_counts, tagCounts=tag_counts, findings=findings, cards=result)


def budget_data(cfg, trend, clean):
    return dict(trend[-1], dailyLimitCNY=cfg["dailyLimitCNY"],
                subscriptionProviders=[clean(provider) for provider in cfg["subscriptionProviders"]],
                trend7d=[{key: value for key, value in entry.items() if key != "outstandingPreholdCNY"}
                         for entry in trend])


def routing_data(home, routing, clean, recent_row):
    tiers = {}
    for tier in ("fast", "code", "deep"):
        chain = routing["tiers"][tier]
        primary = ""
        if chain:
            provider, model = (clean(chain[0][key]) for key in ("provider", "model"))
            primary = clean(f"{provider}/{model}") if provider and model else ""
        tiers[tier] = dict(calls=0, fallbacks=0, primary=primary)
    for row in jsonl(home/"logs"/"routing.jsonl"):
        tier = row.get("tier")
        if tier in ("fast", "code", "deep") and recent_row(row):
            tiers[tier]["calls"] += 1
            tried = row.get("tried")
            tiers[tier]["fallbacks"] += isinstance(tried, list) and len(tried) > 1
    return dict(windowHours=24, tiers=tiers)


def defense_data(home, cfg, handoff, backup_bytes):
    guard = cfg["guard"]
    habits, habits_bytes = injection_file(home/"habits.md")
    index, _ = injection_file(home/"playbooks"/"INDEX.md")
    name = re.sub(r"[\r\n]", " ", cfg["identity"].get("assistantName", ""))
    card, _ = injection_file(home/"identity-card.md")
    # Measure the identity block without expanding the private form of address.
    card = re.sub(r"\{\{(assistantName|callUser)\}\}",
                  lambda match: name if match[1] == "assistantName" else "",
                  card or "{{assistantName}} {{callUser}}")
    safe = "画像与敏感资料仅本地；外部动作逐次授权。"
    blocks = dict(identity=f"{safe}\n{card}", handoff=injection_text(handoff), habits=habits, index=index)
    injection = dict(totalLimitBytes=sum(LIMITS.values()))
    for key, text in blocks.items():
        limit = max(0, min(cfg["injection"].get(key+"Bytes", LIMITS[key]), LIMITS[key]))
        remaining = limit
        for line in text.replace("\r\n", "\n").split("\n"):
            size = len(line.encode("utf-8")) + 1
            if line.strip() and size <= remaining:
                remaining -= size
        injection[key] = dict(usedBytes=max(0, limit - remaining - 1), limitBytes=limit)
    try:
        ledger = json.loads(read_text(home/"tombstone-ledger.json") or "{}")
        count = len(ledger["tombstones"]) if isinstance(ledger["tombstones"], list) else 0
    except (ValueError, KeyError, TypeError):
        count = 0
    habit_rows = [line for line in habits.splitlines() if line.startswith("|")]
    habits_count = sum(
        [part.strip() for part in line.strip("|").split("|")]
        not in (["类别", "触发条件", "规则"], ["---", "---", "---"]) for line in habit_rows
    )
    return dict(injection=injection,
                backup=dict(usedBytes=backup_bytes, **{key: int(guard["backup"][key])
                                                       for key in ("maxMB", "ttlDays", "dedupMin")}),
                tombstone=dict(count=count, hindsightEnabled=cfg["hindsight"]["enabled"] is True),
                memory=dict(habitsCount=habits_count, habitsMax=25,
                            habitsBytes=habits_bytes,
                            habitsMaxBytes=LIMITS["habits"], playbooksMax=20,
                            playbooksCount=sum(p.name != "INDEX.md" and p.is_file()
                                               for p in (home/"playbooks").glob("*.md"))),
                guards=dict(protectedPathCount=len(guard["protectedPaths"]),
                            sensitivePathCount=len(guard["sensitivePaths"]),
                            sensitiveTermCount=len(guard["sensitiveTerms"]),
                            crossWorkspaceWrite="allow" if guard.get("crossWorkspaceWrite") == "allow" else "deny",
                            breakerThreshold=int(guard["breaker"]["threshold"]),
                            breakerTtlMin=int(guard["breaker"]["ttlMin"])))


def dashboard(home, cfg, now, manual, handoff, updated_at, has_prev, cards, recent, recent_row, report, trend):
    clean = redactor(home, cfg["guard"])
    zone = clean(cfg["budget"]["timezone"])
    budget = budget_data(cfg["budget"], trend, clean)
    board = board_data(cards, clean, int(cfg["board"].get("staleDays", 3)))
    runs = [row for row in reversed(recent) if row.get("kind") == "external-settle"]
    external = dict(total=len(runs), ok=sum(row.get("ok") is True for row in runs),
                    failed=sum(row.get("ok") is False for row in runs),
                    timedOut=sum(row.get("timed_out") is True for row in runs), recent=[])
    for row in runs[:5]:
        ident = row.get("run_id")
        external["recent"].append(dict(
            runId=clean(ident, 8) if isinstance(ident, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", ident) else "",
            backend=clean(row.get("backend")), ok=row.get("ok") is True, timedOut=row.get("timed_out") is True,
            exitCode=row.get("exit_code") if type(row.get("exit_code")) is int else None,
            durationMs=row.get("duration_ms") if type(row.get("duration_ms")) is int else None))
    reasons = {"protected-path", "backup-failed", "cross-workspace", "circuit-open", "invalid-config",
               "guard-check-failed", "sensitive-path", "tombstone"}
    denials = Counter()
    for row in recent:
        if row.get("kind") == "guard-deny":
            reason = row.get("reason")
            denials[reason if isinstance(reason, str) and reason in reasons else "other"] += 1
    alerts = []
    spent = budget["costCNY"] + budget["outstandingPreholdCNY"]
    if 0 < budget["dailyLimitCNY"] <= spent:
        alerts.append("budget_alert")
    if any(board["findings"].values()) or report["guard_denials"] or report["circuit_opens"] or budget["unpriced"]:
        alerts.append("soft_gate_alert")
    if cards is None:
        alerts.append("unknown")
    return dict(schemaVersion="1.0", generatedAt=now.isoformat(), timezone=zone, hostVersion="DSH 0.2.2-rc.1",
                assistantName=clean(cfg["identity"].get("assistantName", "大统领")) or "大统领",
                health=dict(status=alerts[0] if alerts else "normal", reasons=alerts),
                handoff=dict(updatedAt=datetime.fromtimestamp(updated_at, timezone.utc).isoformat(),
                             hasPrevBackup=has_prev, sections=handoff_sections(manual, clean),
                             auto24h=dict(externalRuns=external, guardDenials=report["guard_denials"],
                                          guardDenialBreakdown=denials, circuitOpens=report["circuit_opens"])),
                board=board, budget=budget, routing=routing_data(home, cfg["routing"], clean, recent_row),
                defense=defense_data(home, cfg, handoff, report["backup_bytes"]))
