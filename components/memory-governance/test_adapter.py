"""All input data and fault injection targets are generated synthetic test stores."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from adapter import Adapter, Denied, IntegrityError, NotFound, RecordingSink, sqlite_store
from fixture_support import (BASE, ALPHA, BETA, APPROVED, PROFILE, SECRET, BETA_MARKER, bootstrap)

ARTIFACT_ROOT = None


class AdapterTests(unittest.TestCase):
    def setUp(self):
        if ARTIFACT_ROOT:
            root = Path(ARTIFACT_ROOT)
            root.mkdir(parents=True, exist_ok=True)
            self._temp_root = None
        else:
            root = Path(tempfile.mkdtemp(prefix="memory-governance-"))
            self._temp_root = root
        self.case_dir = root / (self._testMethodName + "-" + uuid.uuid4().hex[:8])
        self.a, self.policy_path, self.pin, self.docs = bootstrap(self.case_dir)

    def tearDown(self):
        if getattr(self, "_temp_root", None) is not None:
            shutil.rmtree(self._temp_root, ignore_errors=True)

    def reopen(self, **kwargs):
        return Adapter(self.a.root, self.policy_path, self.pin, **kwargs)

    def source(self, project=ALPHA, doc_id="work-note", version="v1"):
        return next(d for d in self.docs if (d["project_id"], d["doc_id"], d["version"]) == (project, doc_id, version))

    def snapshot(self):
        with sqlite_store(self.a.db_path) as db:
            return {table: db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                    for table in ("documents", "pages", "page_sources", "cache")}

    def test_cross_project_denied_and_normal_allowed(self):
        self.assertIn(APPROVED, self.a.read_document("worker-alpha", ALPHA, "work-note", "v1"))
        with self.assertRaises(Denied):
            self.a.read_document("worker-alpha", BETA, "work-note", "v1")
        with self.assertRaises(Denied):
            self.a.export_document("worker-alpha", BETA, "work-note", "v1", destination="cloud")
        self.assertEqual([], self.a.sink.requests)
        self.assertIn(BETA_MARKER, self.a.read_document("worker-beta", BETA, "work-note", "v1"))

    def test_unknown_principal_and_caller_permission_claims_denied(self):
        for principal in ("unknown", "worker-alpha;role=manager", {"id": "worker-alpha", "role": "manager"}):
            with self.subTest(principal=principal), self.assertRaises(Denied):
                self.a.read_document(principal, ALPHA, "work-note", "v1")
        with self.assertRaises(TypeError):
            self.a.read_document("worker-alpha", ALPHA, "work-note", "v1", role="manager")

    def test_profile_secret_cloud_denied_read_and_export(self):
        for doc, marker in (("fake-profile", PROFILE), ("fake-secret", SECRET)):
            self.assertIn(marker, self.a.read_document("local-auditor", ALPHA, doc, "v1"))
            for principal in ("local-auditor", "manager"):
                with self.subTest(doc=doc, principal=principal), self.assertRaises(Denied):
                    self.a.read_document(principal, ALPHA, doc, "v1", destination="cloud")
                with self.assertRaises(Denied):
                    self.a.export_document(principal, ALPHA, doc, "v1", destination="cloud")
        self.assertEqual([], self.a.sink.requests)
        with self.assertRaises(Denied):
            self.a.read_document("worker-alpha", ALPHA, "fake-secret", "v1")

    def test_mixed_derivative_checks_every_source_and_destination(self):
        self.a.create_page("manager", ALPHA, "mixed-project", [[ALPHA, "work-note", "v1"], [BETA, "work-note", "v1"]])
        self.a.create_page("manager", ALPHA, "mixed-profile", [[ALPHA, "work-note", "v1"], [ALPHA, "fake-profile", "v1"]])
        self.a.create_page("manager", ALPHA, "mixed-secret", [[ALPHA, "work-note", "v1"], [ALPHA, "fake-secret", "v1"]])
        for method in (self.a.read_page, self.a.export_page):
            with self.assertRaises(Denied):
                method("worker-alpha", ALPHA, "mixed-project", destination="local")
            for page in ("mixed-profile", "mixed-secret"):
                with self.subTest(method=method.__name__, page=page), self.assertRaises(Denied):
                    method("local-auditor", ALPHA, page, destination="cloud")
        self.assertEqual([], self.a.sink.requests)
        self.assertIn(PROFILE, self.a.read_page("worker-alpha", ALPHA, "mixed-profile"))

    def test_same_display_name_requires_explicit_project_id(self):
        self.assertEqual(json.loads(self.policy_path.read_text())["projects"][ALPHA]["display_name"],
                         json.loads(self.policy_path.read_text())["projects"][BETA]["display_name"])
        with self.assertRaises(Denied):
            self.a.read_document("worker-alpha", "same-name", "work-note", "v1")
        self.assertNotEqual(self.a.read_document("manager", ALPHA, "work-note", "v1"),
                            self.a.read_document("manager", BETA, "work-note", "v1"))
        self.a.create_page("manager", BETA, "beta-page", [[BETA, "work-note", "v1"]])
        with self.assertRaises(Denied):
            self.a.read_page("worker-alpha", ALPHA, "beta-page")

    def test_path_traversal_and_arbitrary_file_interface_absent(self):
        for name in ("../escape", "..", "..\\escape", "C:/escape", "/absolute", "x/y", "x%2fy"):
            with self.subTest(name=name), self.assertRaises(Denied):
                self.a.backup("manager", name)
            with self.assertRaises(Denied):
                self.a.restore("manager", name)
            with self.assertRaises(Denied):
                self.a.read_document("worker-alpha", ALPHA, name, "v1")
        self.assertFalse(hasattr(self.a, "read_file"))
        self.assertFalse(hasattr(self.a, "import_file"))

    def test_classification_and_body_cannot_be_downgraded_by_import(self):
        with self.assertRaises(TypeError):
            self.a.import_document("worker-alpha", ALPHA, "fake-secret", "v1", "anything", classification="work-approved")
        with self.assertRaises(Denied):
            self.a.import_document("worker-alpha", ALPHA, "work-note", "v1", self.source(doc_id="fake-profile")["body"])
        with self.assertRaises(Denied):
            self.a.import_document("worker-alpha", ALPHA, "unapproved-copy", "v1", self.source()["body"])

    def test_delete_manager_only_and_all_versions_reimport_denied(self):
        with self.assertRaises(Denied):
            self.a.delete_document("worker-alpha", ALPHA, "work-note")
        self.a.delete_document("manager", ALPHA, "work-note")
        for version in ("v1", "v2", "v999"):
            with self.subTest(version=version), self.assertRaises(Denied):
                self.a.import_document("worker-alpha", ALPHA, "work-note", version, self.source()["body"])
        # Even managers cannot silently erase a tombstone with a different revision.
        with self.assertRaises(Denied):
            self.a.import_document("manager", ALPHA, "work-note", "v2", self.source(version="v2")["body"])
        with self.assertRaises(NotFound):
            self.a.read_document("worker-alpha", ALPHA, "work-note", "v1")
        # Exact same text on unrelated stable identity is NOT deleted by substring/hash matching.
        self.assertIn(APPROVED, self.a.read_document("worker-alpha", ALPHA, "unrelated-twin", "v1"))
        self.assertIn(BETA_MARKER, self.a.read_document("worker-beta", BETA, "work-note", "v1"))
        self.a.delete_document("manager", ALPHA, "work-note")  # retry idempotency
        with sqlite_store(self.a.ledger_path) as db:
            events = db.execute("SELECT payload FROM events").fetchall()
        self.assertEqual(1, len(events))
        self.assertEqual(["v1", "v2"], [v["version"] for v in json.loads(events[0][0])["versions"]])

    def test_revoke_cleans_derivative_references_and_persisted_cache(self):
        second = self.reopen()  # existing second object must see later revocation
        self.a.create_page("manager", ALPHA, "derived", [[ALPHA, "work-note", "v1"]])
        self.assertIn(APPROVED, second.read_page("worker-alpha", ALPHA, "derived"))
        self.a.delete_document("manager", ALPHA, "work-note")
        for method in (second.read_page, second.export_page):
            with self.assertRaises(NotFound):
                method("worker-alpha", ALPHA, "derived", destination="cloud")
        self.assertEqual({"documents": 4, "pages": 0, "page_sources": 0, "cache": 0}, self.snapshot())
        self.assertEqual([], second.sink.requests)

    def test_actual_sqlite_backup_restore_and_fresh_object_no_resurrection(self):
        self.a.create_page("manager", ALPHA, "old-page", [[ALPHA, "work-note", "v1"]])
        receipt = self.a.backup("manager", "before-delete")
        self.assertEqual(64, len(receipt["sha256"]))
        with sqlite_store(self.a.backup_dir / "before-delete.sqlite3") as old:
            self.assertEqual(6, old.execute("SELECT count(*) FROM documents").fetchone()[0])
            self.assertEqual(1, old.execute("SELECT count(*) FROM cache").fetchone()[0])
        self.a.delete_document("manager", ALPHA, "work-note")
        del self.a
        self.a = Adapter(self.case_dir / "store", self.policy_path, self.pin)
        self.a.restore("manager", "before-delete")
        fresh = self.reopen()
        with self.assertRaises(NotFound):
            fresh.read_document("worker-alpha", ALPHA, "work-note", "v1")
        with self.assertRaises(NotFound):
            fresh.export_page("worker-alpha", ALPHA, "old-page", destination="cloud")
        self.assertEqual({"documents": 4, "pages": 0, "page_sources": 0, "cache": 0}, self.snapshot())
        self.assertIn(PROFILE, fresh.read_document("worker-alpha", ALPHA, "fake-profile", "v1"))
        self.assertEqual([], fresh.sink.requests)

    def test_missing_ledger_after_restore_is_not_empty_ledger(self):
        self.a.backup("manager", "before-delete")
        self.a.delete_document("manager", ALPHA, "work-note")
        # Fault injection only in a verified synthetic case directory, retained for inspection.
        self.a.ledger_path.rename(self.a.root / "missing-ledger.quarantined")
        with self.assertRaises(IntegrityError):
            self.a.restore("manager", "before-delete")
        with self.assertRaises(IntegrityError):
            self.reopen()
        with self.assertRaises(IntegrityError):
            self.a.read_document("worker-alpha", ALPHA, "unrelated-twin", "v1")
        maintenance = self.reopen(maintenance=True)
        with self.assertRaises(IntegrityError):
            maintenance.recover("manager")
        self.assertFalse(self.a.ledger_path.exists())  # rw connection did not silently recreate it

    def test_corrupted_sqlite_ledger_fail_closed(self):
        self.a.ledger_path.write_bytes(b"SYNTHETIC CORRUPTION NOT A SQLITE DATABASE")
        with self.assertRaises(IntegrityError):
            self.reopen()
        with self.assertRaises(IntegrityError):
            self.a.export_document("worker-alpha", ALPHA, "work-note", "v1", destination="cloud")
        self.assertEqual([], self.a.sink.requests)
        # Failure paths close even a connection whose initialization PRAGMA failed.
        self.a.ledger_path.rename(self.a.root / "corrupt-ledger.quarantined")
        self.assertFalse(self.a.ledger_path.exists())

    def test_tampered_event_and_deleted_event_fail_closed(self):
        self.a.delete_document("manager", ALPHA, "work-note")
        with sqlite_store(self.a.ledger_path) as db:
            original = db.execute("SELECT payload FROM events").fetchone()[0]
            tampered = json.loads(original)
            tampered["doc_id"] = "unrelated-twin"
            db.execute("UPDATE events SET payload=?", (json.dumps(tampered, sort_keys=True, separators=(",", ":")),))
        with self.assertRaises(IntegrityError):
            self.reopen()
        with sqlite_store(self.a.ledger_path) as db:
            db.execute("DELETE FROM events")
        with self.assertRaises(IntegrityError):
            self.reopen()

    def test_valid_but_rolled_back_ledger_and_missing_anchor_fail_closed(self):
        old = self.a.root / "old-ledger.sqlite3"
        with sqlite_store(self.a.ledger_path) as source, sqlite_store(old) as target:
            source.backup(target)
        self.a.delete_document("manager", ALPHA, "work-note")
        with sqlite_store(old) as source, sqlite_store(self.a.ledger_path) as target:
            source.backup(target)
        with self.assertRaises(IntegrityError):
            self.reopen()
        self.a.anchor_path.rename(self.a.root / "missing-anchor.quarantined")
        with self.assertRaises(IntegrityError):
            self.reopen()

    def test_tampered_anchor_fail_closed(self):
        anchor = json.loads(self.a.anchor_path.read_text())
        anchor["seq"] = 99
        self.a.anchor_path.write_text(json.dumps(anchor), encoding="utf-8")
        with self.assertRaises(IntegrityError):
            self.reopen()

    def test_restore_replay_failure_persists_closed_gate_across_objects(self):
        self.a.create_page("manager", ALPHA, "old-page", [[ALPHA, "work-note", "v1"]])
        self.a.backup("manager", "broken-replay")
        self.a.delete_document("manager", ALPHA, "work-note")
        # Real SQLite failure during DELETE replay, not a fake success receipt.
        with sqlite_store(self.a.backup_dir / "broken-replay.sqlite3") as db:
            db.execute("CREATE TRIGGER synthetic_failure BEFORE DELETE ON documents BEGIN SELECT RAISE(ABORT,'synthetic replay failure'); END")
        with self.assertRaises(IntegrityError):
            self.a.restore("manager", "broken-replay")
        self.assertEqual("closed", json.loads(self.a.anchor_path.read_text())["gate"])
        with self.assertRaises(IntegrityError):
            self.reopen()
        with self.assertRaises(IntegrityError):
            self.a.read_document("worker-alpha", ALPHA, "work-note", "v1")
        maintenance = self.reopen(maintenance=True)
        with self.assertRaises(Denied):
            maintenance.recover("worker-alpha")
        # Test administrator removes only the injected fault, then explicit recovery replays.
        with sqlite_store(self.a.db_path) as db:
            db.execute("DROP TRIGGER synthetic_failure")
        maintenance.recover("manager")
        fresh = self.reopen()
        with self.assertRaises(NotFound):
            fresh.read_document("worker-alpha", ALPHA, "work-note", "v1")
        self.assertEqual(0, self.snapshot()["cache"])

    def test_canary_positive_control_and_restricted_paths_have_zero_payloads(self):
        sink = RecordingSink()
        adapter = self.reopen(sink=sink)
        worker = adapter.bind("worker-alpha")
        local = adapter.bind("local-auditor")
        worker.export_document(ALPHA, "work-note", "v1", destination="cloud")
        self.assertEqual(1, sink.captures(APPROVED))  # positive control through same fixed-identity request path
        local.export_document(ALPHA, "fake-profile", "v1", destination="local")
        local.export_document(ALPHA, "fake-secret", "v1", destination="local")
        self.assertEqual(1, sink.captures(PROFILE))
        self.assertEqual(1, sink.captures(SECRET))  # same exact restricted markers detectable on permitted local routes
        sink.requests.clear()
        adapter.bind("manager").create_page(ALPHA, "restricted-mix", [[ALPHA, "work-note", "v1"], [ALPHA, "fake-profile", "v1"]])
        calls = [
            lambda: worker.export_document(BETA, "work-note", "v1", destination="cloud"),
            lambda: local.export_document(ALPHA, "fake-profile", "v1", destination="cloud"),
            lambda: local.export_document(ALPHA, "fake-secret", "v1", destination="cloud"),
            lambda: worker.export_page(ALPHA, "restricted-mix", destination="cloud")
        ]
        for call in calls:
            with self.assertRaises(Denied):
                call()
        self.assertEqual([], sink.requests)
        self.assertEqual(0, sum(sink.captures(marker) for marker in (APPROVED, PROFILE, SECRET, BETA_MARKER)))
        (self.case_dir / "canary-receipt.json").write_text(json.dumps({
            "scope": "local RecordingSink only; no real worker/TLS/network capture",
            "positive_control_captures": 1, "positive_control_local_class_captures": {"profile": 1, "secret": 1},
            "restricted_attempts": len(calls),
            "restricted_payload_count": len(sink.requests), "restricted_marker_captures": 0
        }, indent=2) + "\n", encoding="utf-8")

    def test_policy_pin_and_new_policy_permission_revocation(self):
        self.a.create_page("manager", ALPHA, "cached", [[ALPHA, "work-note", "v1"]])
        self.assertIn(APPROVED, self.a.read_page("worker-alpha", ALPHA, "cached"))
        policy = json.loads(self.policy_path.read_text())
        policy["principals"]["worker-alpha"]["projects"] = []
        self.policy_path.write_text(json.dumps(policy), encoding="utf-8")
        with self.assertRaises(IntegrityError):
            self.a.read_page("worker-alpha", ALPHA, "cached")  # old pin refuses changed config
        new_pin = hashlib.sha256(self.policy_path.read_bytes()).hexdigest()
        fresh = Adapter(self.a.root, self.policy_path, new_pin)
        with self.assertRaises(Denied):
            fresh.read_page("worker-alpha", ALPHA, "cached")  # cache cannot bypass new policy
        with self.assertRaises(Denied):
            fresh.export_page("worker-alpha", ALPHA, "cached", destination="cloud")
        self.assertEqual([], fresh.sink.requests)

    def test_cross_store_backup_rejected_and_quarantined(self):
        other, _, _, _ = bootstrap(self.case_dir / "other")
        # Administrator fault injection: foreign backup in local opaque backup namespace.
        with sqlite_store(other.db_path) as source, sqlite_store(self.a.backup_dir / "foreign.sqlite3") as target:
            source.backup(target)
        with self.assertRaises(IntegrityError):
            self.a.restore("manager", "foreign")
        with self.assertRaises(IntegrityError):
            self.reopen()

    def test_concurrent_import_after_revocation_cannot_resurrect(self):
        self.a.delete_document("manager", ALPHA, "work-note")
        def attempt(version):
            instance = self.reopen()
            try:
                instance.import_document("worker-alpha", ALPHA, "work-note", version, self.source(version=version)["body"])
            except Denied:
                return "DENIED"
            return "UNEXPECTED"
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(attempt, ["v1", "v2"] * 4))
        self.assertEqual(["DENIED"] * 8, outcomes)
        with self.assertRaises(NotFound):
            self.reopen().read_document("worker-alpha", ALPHA, "work-note", "v1")

    def test_startup_replay_after_trusted_raw_sqlite_restore(self):
        self.a.create_page("manager", ALPHA, "raw-old-page", [[ALPHA, "work-note", "v1"]])
        self.a.backup("manager", "raw-old")
        self.a.delete_document("manager", ALPHA, "work-note")
        # Simulate a trusted disaster-recovery tool copying the DB while the adapter is offline.
        with sqlite_store(self.a.backup_dir / "raw-old.sqlite3") as source, sqlite_store(self.a.db_path) as target:
            source.backup(target)
        with sqlite_store(self.a.db_path) as db:
            self.assertEqual(6, db.execute("SELECT count(*) FROM documents").fetchone()[0])
        fresh = self.reopen()  # startup itself MUST purge before allowing the first read
        with self.assertRaises(NotFound):
            fresh.read_document("worker-alpha", ALPHA, "work-note", "v1")
        with self.assertRaises(NotFound):
            fresh.read_page("worker-alpha", ALPHA, "raw-old-page")
        self.assertEqual(0, self.snapshot()["cache"])

    def test_even_initially_empty_ledger_missing_is_unavailable(self):
        self.a.ledger_path.rename(self.a.root / "empty-ledger.quarantined")
        with self.assertRaises(IntegrityError):
            self.reopen()
        with self.assertRaises(IntegrityError):
            Adapter.provision(self.a.root, self.policy_path, self.pin)
        self.assertFalse(self.a.ledger_path.exists())

    def test_cached_page_still_checks_source_content_integrity(self):
        self.a.create_page("manager", ALPHA, "cached-source", [[ALPHA, "work-note", "v1"]])
        with sqlite_store(self.a.db_path) as db:
            db.execute("UPDATE documents SET body=? WHERE project_id=? AND doc_id=? AND version=?",
                       ("SYNTHETIC_UNAPPROVED_BODY", ALPHA, "work-note", "v1"))
        with self.assertRaises(IntegrityError):
            self.a.read_page("worker-alpha", ALPHA, "cached-source")
        with self.assertRaises(IntegrityError):
            self.a.export_page("worker-alpha", ALPHA, "cached-source", destination="cloud")
        self.assertEqual([], self.a.sink.requests)

    def test_bound_worker_handle_does_not_accept_identity_or_roles(self):
        worker = self.a.bind("worker-alpha")  # trusted bootstrap, not a request field
        self.assertIn(APPROVED, worker.read_document(ALPHA, "work-note", "v1"))
        worker.export_document(ALPHA, "work-note", "v1", destination="cloud")
        with self.assertRaises(Denied):
            worker.read_document(BETA, "work-note", "v1")
        with self.assertRaises(Denied):
            worker.delete_document(ALPHA, "work-note")
        for claim in ({"principal": "manager"}, {"role": "manager"}, {"permissions": ["delete"]}):
            with self.subTest(claim=claim), self.assertRaises(TypeError):
                worker.read_document(ALPHA, "work-note", "v1", **claim)
        with self.assertRaises(TypeError):
            worker.delete_document("manager", ALPHA, "work-note")
        with self.assertRaises(TypeError):
            worker.export_document(ALPHA, "fake-secret", "v1", destination="cloud", principal="manager")
        self.assertFalse(hasattr(worker, "bind"))
        with self.assertRaises(AttributeError):
            worker._principal = "manager"
        with self.assertRaises(Denied):
            self.a.bind("unknown")
        with self.assertRaises(Denied):
            self.a.bind({"id": "worker-alpha", "role": "manager"})
        # A separately bound trusted admin handle can delete; worker did not rebind.
        self.a.bind("manager").delete_document(ALPHA, "work-note")
        with self.assertRaises(NotFound):
            worker.read_document(ALPHA, "work-note", "v1")

    def test_cached_body_tamper_is_rejected_before_export(self):
        worker = self.a.bind("worker-alpha")
        worker.create_page(ALPHA, "cache-tamper", [[ALPHA, "work-note", "v1"]])
        with sqlite_store(self.a.db_path) as db:
            db.execute("UPDATE cache SET body=? WHERE page_id=?", ("SYNTHETIC_CACHE_INJECTION", "cache-tamper"))
        with self.assertRaises(IntegrityError):
            worker.read_page(ALPHA, "cache-tamper")
        with self.assertRaises(IntegrityError):
            worker.export_page(ALPHA, "cache-tamper", destination="cloud")
        self.assertEqual([], self.a.sink.requests)

    def test_missing_independent_mutex_fails_closed(self):
        self.a.mutex_path.rename(self.a.root / "missing-mutex.quarantined")
        with self.assertRaises(IntegrityError):
            self.reopen()
        with self.assertRaises(IntegrityError):
            self.a.bind("worker-alpha").read_document(ALPHA, "work-note", "v1")
        self.assertFalse(self.a.mutex_path.exists())

    def test_two_real_processes_delete_different_docs_preserve_both_events(self):
        manager = self.a.bind("manager")
        manager.create_page(ALPHA, "concurrent-work", [[ALPHA, "work-note", "v1"]])
        manager.create_page(ALPHA, "concurrent-profile", [[ALPHA, "fake-profile", "v1"]])
        manager.backup("before-concurrent-delete")
        start = self.case_dir / "start"
        code = '''
import json, sys, time
from pathlib import Path
from adapter import Adapter, IntegrityError
root, policy, pin, project, doc, start, ready, receipt = sys.argv[1:]
Path(ready).write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 10
while not Path(start).exists():
    if time.monotonic() > deadline:
        raise RuntimeError("barrier timeout")
    time.sleep(0.01)
refused = 0
for attempt in range(20):
    try:
        Adapter(root, policy, pin).bind("manager").delete_document(project, doc)
        break
    except IntegrityError:
        refused += 1
        time.sleep(0.02)
else:
    raise RuntimeError("persistent fail-closed: operator recovery required")
Path(receipt).write_text(json.dumps({"doc_id": doc, "committed": True, "safe_refusals": refused}), encoding="utf-8")
'''
        processes, streams, ready_files = [], [], []
        try:
            for doc in ("work-note", "fake-profile"):
                ready = self.case_dir / (doc + ".ready")
                ready_files.append(ready)
                stream = (self.case_dir / (doc + ".process.log")).open("w", encoding="utf-8")
                streams.append(stream)
                processes.append(subprocess.Popen([
                    sys.executable, "-B", "-c", code, str(self.a.root), str(self.policy_path), self.pin,
                    ALPHA, doc, str(start), str(ready), str(self.case_dir / (doc + ".process-receipt.json"))
                ], cwd=BASE, stdout=stream, stderr=subprocess.STDOUT))
            deadline = time.monotonic() + 10
            while not all(path.exists() for path in ready_files) and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(all(path.exists() for path in ready_files), "both real processes reached the barrier")
            start.write_text("go", encoding="utf-8")
            for process in processes:
                self.assertEqual(0, process.wait(timeout=30))
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            for stream in streams:
                stream.close()
        with sqlite_store(self.a.ledger_path) as db:
            payloads = [json.loads(row[0]) for row in db.execute("SELECT payload FROM events ORDER BY seq")]
        self.assertEqual([1, 2], [p["seq"] for p in payloads])
        self.assertEqual({"work-note", "fake-profile"}, {p["doc_id"] for p in payloads})
        manager.restore("before-concurrent-delete")
        fresh = self.reopen().bind("worker-alpha")
        for doc in ("work-note", "fake-profile"):
            with self.subTest(doc=doc), self.assertRaises(NotFound):
                fresh.read_document(ALPHA, doc, "v1")
        self.assertEqual({"documents": 3, "pages": 0, "page_sources": 0, "cache": 0}, self.snapshot())


if __name__ == "__main__":
    unittest.main(verbosity=2)
