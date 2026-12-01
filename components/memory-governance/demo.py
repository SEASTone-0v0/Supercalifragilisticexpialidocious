"""Fully offline synthetic allow/deny/delete/real-backup/reopen demonstration."""
from datetime import datetime, timezone
import json
import uuid

from adapter import Adapter, Denied, NotFound, sqlite_store
from fixture_support import BASE, ALPHA, BETA, APPROVED, bootstrap


def main():
    directory = BASE / "artifacts" / (datetime.now(timezone.utc).strftime("demo-%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8])
    adapter, policy_path, pin, _ = bootstrap(directory)
    manager = adapter.bind("manager")  # trusted synthetic bootstrap; not worker input
    worker = adapter.bind("worker-alpha")
    manager.create_page(ALPHA, "approved-page", [[ALPHA, "work-note", "v1"]])
    manager.backup("before-delete")
    worker.export_document(ALPHA, "work-note", "v1", destination="cloud")
    positive = adapter.sink.captures(APPROVED)
    adapter.sink.requests.clear()
    denied = 0
    for project, doc in ((BETA, "work-note"), (ALPHA, "fake-profile")):
        try:
            worker.export_document(project, doc, "v1", destination="cloud")
        except Denied:
            denied += 1
    manager.delete_document(ALPHA, "work-note")
    manager.restore("before-delete")
    fresh = Adapter(adapter.root, policy_path, pin)
    fresh_worker = fresh.bind("worker-alpha")
    absent = 0
    for query in (
        lambda: fresh_worker.read_document(ALPHA, "work-note", "v1"),
        lambda: fresh_worker.read_page(ALPHA, "approved-page")
    ):
        try:
            query()
        except NotFound:
            absent += 1
    with sqlite_store(fresh.db_path) as db:
        counts = {table: db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                  for table in ("documents", "pages", "page_sources", "cache")}
    receipt = {"at": datetime.now(timezone.utc).isoformat(), "scope": "new offline adapter; synthetic only",
               "positive_canary_captures": positive, "restricted_attempts_denied": denied,
               "restricted_payloads": len(adapter.sink.requests), "post_restore_absent_checks": absent,
               "post_restore_rows": counts, "artifact_directory": str(directory),
               "real_network_requests": 0, "production_hindsight_tested": False}
    (directory / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0 if (positive, denied, absent, len(adapter.sink.requests)) == (1, 2, 2, 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
