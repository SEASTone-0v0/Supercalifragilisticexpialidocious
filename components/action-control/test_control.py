"""Controller-module tests, NOT Host T01--T15 acceptance.

All effects and databases are synthetic, local and scoped below this directory.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from controller import (Controller, DEFAULT_POLICY, Denied, PersistentSink,
                        connect, fingerprint, load_policy, shanghai_day, validate_policy)

ROOT = Path(__file__).resolve().parent
BASE_TIME = datetime(2026, 11, 13, 2, 0, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self):
        self.now = BASE_TIME

    def __call__(self):
        return self.now


class ControlTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "test-runs").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="case-", dir=ROOT / "test-runs")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.clock = Clock()
        self.db = self.path / "control.sqlite"
        self.sink_path = self.path / "sink.sqlite"
        self.control = Controller(self.db, clock=self.clock)
        self.sink = PersistentSink(self.sink_path)
        self.evidence = {}

    def bind(self, task="host-1", run="run-1", account="account-1", reserve=100, kind="short"):
        return self.control.bind_run(task, run, {"version": 1}, account, kind, reserve)

    def grant(self, task="host-1", run="run-1", grant="grant-1", expiry=None):
        self.control.issue_grant(grant, task, run, "counter", "synthetic_increment",
                                 "synthetic://local/counter", expiry or self.clock() + 2000,
                                 "synthetic-authorization-record")

    def setup_action(self, reserve=100):
        self.bind(reserve=reserve)
        self.grant()
        epoch = self.control.activate("host-1", "run-1", "manual-synthetic-activation")
        self.prepare(epoch)
        return epoch

    def prepare(self, epoch, key="op-1", cost=100, payload=None, **changes):
        args = dict(key=key, task_id="host-1", run_id="run-1", grant_id="grant-1",
                    target="counter", resource="synthetic://local/counter",
                    payload={"delta": 1} if payload is None else payload,
                    cost_cents=cost, epoch=epoch)
        args.update(changes)
        return self.control.prepare(**args)

    def row(self, table, index=0):
        return self.control.inspect()[table][index]

    def race(self, functions):
        barrier = threading.Barrier(len(functions))
        def run(fn):
            barrier.wait(timeout=5)
            try:
                fn()
                return "accepted"
            except Denied as exc:
                return "denied: " + str(exc)
        with ThreadPoolExecutor(max_workers=len(functions)) as pool:
            outcomes = list(pool.map(run, functions))
        self.evidence["race_outcomes"] = outcomes
        return outcomes

    def child(self, mode):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        # No piped stdio, network, process services or external runtime dependencies.
        result = subprocess.run([sys.executable, "-B", str(ROOT / "crash_worker.py"),
                                 str(self.db), str(self.sink_path), mode, str(self.clock())],
                                env=env, cwd=ROOT, timeout=15)
        expected = {"before_effect": 71, "after_effect": 72, "after_event": 73}[mode]
        self.assertEqual(result.returncode, expected)
        self.evidence["real_child_exit_code"] = result.returncode
        with connect(self.db) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with connect(self.sink_path) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.evidence["sqlite_reopen_integrity"] = "ok"

    def test_fail_closed_real_adapter_paths_and_external_notifications(self):
        epoch = self.setup_action()
        calls = []
        class UnapprovedAdapter:
            def apply(inner_self, *args):
                calls.append(args)
                return {"status": "applied"}
        for method in (lambda: self.control.execute("op-1", epoch, UnapprovedAdapter()),
                       lambda: self.control.reconcile("op-1", UnapprovedAdapter()),
                       lambda: self.control.dispatch_event("unknown", UnapprovedAdapter())):
            with self.assertRaises(Denied):
                method()
        self.assertEqual(calls, [])
        for outside in (ROOT / "outside.sqlite", ROOT.parent / "outside.sqlite",
                        ROOT / "test-runs" / "not-an-isolated-run.sqlite"):
            with self.assertRaises(Denied):
                Controller(outside)
            with self.assertRaises(Denied):
                PersistentSink(outside)
            self.assertFalse(outside.exists())
        other = PersistentSink(self.path / "wrong-sink.sqlite")
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, other)
        for key, value in (("external_notifications_enabled", True),
                           ("external_notifications_enabled", 0),
                           ("notification_mode", "email"), ("quiet_hours", "22:00-08:00")):
            with self.assertRaises(Denied):
                validate_policy(dict(DEFAULT_POLICY, **{key: value}))
        self.evidence.update(unapproved_adapter_calls=0, outside_files_created=0,
                             external_notifications_enabled=False)

    def test_policy_strict_schema_and_hash(self):
        loaded = load_policy(ROOT / "policy.json")
        self.assertEqual(loaded, DEFAULT_POLICY)
        self.assertEqual(fingerprint(loaded), self.control.policy_version)
        for field, value in (("task_budget_cents", 2001), ("daily_budget_cents", 5001),
                             ("max_retries", 3), ("max_active_tasks", True),
                             ("short_timeout_seconds", 180.0), ("lease_seconds", 0),
                             ("day_timezone", "UTC"), ("allowed_actions", ["send_email"])):
            with self.subTest(field=field):
                candidate = copy.deepcopy(DEFAULT_POLICY)
                candidate[field] = value
                with self.assertRaises(Denied):
                    validate_policy(candidate)
        for candidate in ({}, dict(DEFAULT_POLICY, arbitrary=True)):
            with self.assertRaises(Denied):
                validate_policy(candidate)
        duplicate = self.path / "duplicate.json"
        duplicate.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        with self.assertRaises(Denied):
            load_policy(duplicate)
        self.evidence["policy_version"] = self.control.policy_version

    def test_pinned_policy_and_immutable_input(self):
        epoch = self.setup_action()
        with self.assertRaises(Denied):
            self.control.bind_run("host-1", "run-1", {"version": 2}, "account-1")
        policy = dict(DEFAULT_POLICY, max_retries=1)
        changed = Controller(self.db, policy=policy, clock=self.clock)
        with self.assertRaises(Denied):
            changed.execute("op-1", epoch, self.sink)
        self.assertEqual(self.sink.count(), 0)
        self.evidence["old_run_policy"] = self.row("run_refs")["policy_version"]
        self.evidence["new_policy"] = changed.policy_version

    def test_policy_snapshot_tampering_rejected(self):
        epoch = self.setup_action()
        with connect(self.db) as db:
            db.execute("UPDATE policies SET snapshot=?", (json.dumps(dict(DEFAULT_POLICY, max_retries=1)),))
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, self.sink)
        self.assertEqual(self.sink.count(), 0)

    def test_target_resource_and_grant_run_binding(self):
        self.bind(reserve=200)
        self.grant()
        epoch = self.control.activate("host-1", "run-1", "manual")
        for changes in ({"target": "new-target"}, {"resource": "synthetic://local/other"},
                        {"resource": "file:///outside"}, {"action": "send_email"}):
            with self.subTest(changes=changes), self.assertRaises(Denied):
                self.prepare(epoch, **changes)
        self.control.bind_run("host-2", "run-2", {"version": 2}, "account-2")
        other_epoch = self.control.activate("host-2", "run-2", "manual")
        with self.assertRaises(Denied):
            self.prepare(other_epoch, task_id="host-2", run_id="run-2")
        self.assertEqual(self.sink.count(), 0)

    def test_grant_expiry_and_revocation_rechecked_at_submit(self):
        epoch = self.setup_action()
        self.control.revoke("grant-1")
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, self.sink)
        with self.assertRaises(Denied):
            self.grant()  # A revoked grant ID is immutable, not silently renewed.
        self.assertEqual(self.sink.count(), 0)
        self.control.issue_grant("new", "host-1", "run-1", "counter", "synthetic_increment",
                                 "synthetic://local/counter", self.clock() + 1, "manual")
        self.prepare(epoch, key="expired", cost=0, grant_id="new")
        self.clock.now += 2
        with self.assertRaises(Denied):
            self.control.execute("expired", epoch, self.sink)
        self.assertEqual(self.sink.count(), 0)

    def test_operation_key_is_stable_across_attempt_and_parameter_conflict(self):
        epoch = self.setup_action()
        self.prepare(epoch)
        with self.assertRaises(Denied):
            self.prepare(epoch, payload={"delta": 2})
        failing = PersistentSink(self.sink_path, fail_before=True)
        self.control.execute("op-1", epoch, failing)
        self.control.execute("op-1", epoch, self.sink)
        self.control.execute("op-1", epoch, self.sink)
        self.assertEqual(self.sink.count(), 1)
        self.assertEqual(self.row("actions")["attempts"], 2)
        self.assertEqual(self.row("run_refs")["spent"], 100)
        self.evidence.update(effect_count=self.sink.count(), attempts=2)

    def test_retry_bound_is_two_additional_attempts(self):
        epoch = self.setup_action()
        failing = PersistentSink(self.sink_path, fail_before=True)
        for _ in range(3):
            self.assertEqual(self.control.execute("op-1", epoch, failing)["status"], "not_applied")
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, self.sink)
        self.assertEqual(self.row("actions")["attempts"], 3)
        self.assertEqual(self.sink.count(), 0)
        self.evidence.update(attempts=3, retries=2, effect_count=0)

    def test_two_real_processes_reserve_budget_after_barrier(self):
        self.bind("preexisting", "r", "preexisting", reserve=2000)
        children = []
        try:
            for index in range(2):
                children.append(subprocess.Popen([
                    sys.executable, "-B", str(ROOT / "race_worker.py"), str(self.db),
                    str(index), str(self.clock())], cwd=ROOT,
                    env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1")))
            deadline = time.monotonic() + 10
            while not all((self.path / (str(i) + ".ready")).exists() for i in range(2)):
                if time.monotonic() >= deadline:
                    self.fail("two-process barrier timed out")
                time.sleep(0.01)
            (self.path / "start-race").write_text("start", encoding="ascii")
            codes = [child.wait(timeout=10) for child in children]
            self.assertEqual(sorted(codes), [0, 10])
            total = sum(r["held"] + r["spent"] for r in self.control.inspect()["run_refs"])
            self.assertEqual(total, 4000)
            self.evidence.update(child_exit_codes=codes, reserved_plus_spent_cents=total,
                                 expected_rejection_exit_code=10)
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)

    def test_two_threads_reserve_daily_budget_atomically(self):
        self.bind("preexisting", "r", "preexisting", reserve=2000)
        controllers = [Controller(self.db, clock=self.clock) for _ in range(2)]
        results = self.race([lambda i=i: controllers[i].bind_run("task-" + str(i), "r", {},
                            "account-" + str(i), reserve_cents=2000) for i in range(2)])
        self.assertEqual(results.count("accepted"), 1)
        total = sum(r["held"] + r["spent"] for r in self.control.inspect()["run_refs"])
        self.assertEqual(total, 4000)
        self.evidence["reserved_plus_spent_cents"] = total

    def test_two_threads_task_budget_and_allocation(self):
        controllers = [Controller(self.db, clock=self.clock) for _ in range(2)]
        results = self.race([lambda i=i: controllers[i].bind_run("same-task", "r" + str(i), {},
                            "a" + str(i), reserve_cents=1500) for i in range(2)])
        self.assertEqual(results.count("accepted"), 1)
        # A separate task can allocate only the amount actually held by its run.
        epoch = self.setup_action(reserve=100)
        self.assertEqual(self.row("actions")["quote"], 100)
        with self.assertRaises(Denied):
            self.prepare(epoch, key="overflow", cost=1)
        for invalid in (-1, 0.5, True):
            with self.assertRaises(Denied):
                self.prepare(epoch, key="invalid", cost=invalid)

    def test_max_two_active_tasks_thread_contention(self):
        controls = [Controller(self.db, clock=self.clock) for _ in range(3)]
        for i, c in enumerate(controls):
            c.bind_run("t" + str(i), "r", {}, "a" + str(i))
        results = self.race([lambda i=i: controls[i].activate("t" + str(i), "r", "manual") for i in range(3)])
        self.assertEqual(results.count("accepted"), 2)
        self.assertEqual(sum(r["gate"] == "active" for r in self.control.inspect()["run_refs"]), 2)

    def test_one_active_run_per_account_thread_contention(self):
        controls = [Controller(self.db, clock=self.clock) for _ in range(2)]
        for i, c in enumerate(controls):
            c.bind_run("t" + str(i), "r", {}, "shared-account")
        results = self.race([lambda i=i: controls[i].activate("t" + str(i), "r", "manual") for i in range(2)])
        self.assertEqual(results.count("accepted"), 1)

    def test_concurrent_duplicate_operation_has_one_effect(self):
        epoch = self.setup_action()
        results = self.race([lambda: self.control.execute("op-1", epoch, self.sink) for _ in range(2)])
        self.assertGreaterEqual(results.count("accepted"), 1)
        self.assertEqual(self.sink.count(), 1)
        self.assertEqual(self.row("run_refs")["spent"], 100)
        self.assertEqual(len(self.control.inspect()["outbox"]), 1)
        self.evidence["effect_count"] = self.sink.count()

    def test_lease_expiry_old_epoch_and_restart_not_autoactivated(self):
        epoch = self.setup_action()
        reopened = Controller(self.db, clock=self.clock)
        with self.assertRaises(Denied):
            reopened.execute("op-1", epoch, self.sink)
        with self.assertRaises(Denied):
            reopened.activate("host-1", "run-1", "manual")  # Old lease still live.
        self.clock.now += 31
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, self.sink)
        new_epoch = reopened.activate("host-1", "run-1", "fresh-manual-activation")
        self.assertGreater(new_epoch, epoch)
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, self.sink)
        self.assertEqual(self.sink.count(), 0)
        reopened.execute("op-1", new_epoch, self.sink)
        self.assertEqual(self.sink.count(), 1)
        self.evidence.update(old_epoch=epoch, new_epoch=new_epoch, effect_count=1)

    def test_short_and_file_wallclock_cannot_be_extended_by_renewal(self):
        self.bind()
        short = self.control.activate("host-1", "run-1", "manual")
        self.bind("file-task", "r", "file-account", kind="file")
        file_epoch = self.control.activate("file-task", "r", "manual")
        for _ in range(5):
            self.clock.now += 29
            self.control.renew("host-1", "run-1", short)
            self.control.renew("file-task", "r", file_epoch)
        self.clock.now = BASE_TIME + 179
        # Both leases expired; manual reactivation preserves original started/deadline.
        short = self.control.activate("host-1", "run-1", "manual")
        self.clock.now = BASE_TIME + 180
        with self.assertRaises(Denied):
            self.control.renew("host-1", "run-1", short)
        self.clock.now = BASE_TIME + 1199
        file_epoch = self.control.activate("file-task", "r", "manual")
        self.clock.now = BASE_TIME + 1200
        with self.assertRaises(Denied):
            self.control.renew("file-task", "r", file_epoch)
        self.evidence.update(short_deadline_seconds=180, file_deadline_seconds=1200)

    def test_shanghai_day_rollover_has_no_cross_day_spend(self):
        before = datetime(2026, 11, 13, 15, 59, 59, tzinfo=timezone.utc).timestamp()
        self.clock.now = before
        epoch = self.setup_action()
        self.assertEqual(shanghai_day(before), "2026-11-13")
        self.clock.now += 1
        self.assertEqual(shanghai_day(self.clock()), "2026-11-14")
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, self.sink)
        self.assertEqual(self.sink.count(), 0)
        self.bind("next-day", "r", "account-2", reserve=2000)
        self.assertEqual(self.row("run_refs", 1)["day"], "2026-11-14")

    def test_settlement_releases_only_unused_reservation(self):
        epoch = self.setup_action(reserve=2000)
        self.control.execute("op-1", epoch, self.sink)
        self.assertEqual((self.row("run_refs")["held"], self.row("run_refs")["spent"]), (1900, 100))
        self.control.finish("host-1", "run-1")
        self.assertEqual((self.row("run_refs")["held"], self.row("run_refs")["spent"]), (0, 100))
        self.control.bind_run("host-1", "next-run", {"version": 2}, "account-1", reserve_cents=1900)
        with self.assertRaises(Denied):
            self.control.bind_run("host-1", "excess", {}, "account-1", reserve_cents=1)
        self.evidence.update(spent_cents=100, released_cents=1900)

    def test_real_process_crash_before_effect_reconcile_then_retry(self):
        self.bind()
        self.grant()
        self.child("before_effect")
        reopened = Controller(self.db, clock=self.clock)
        self.assertEqual(self.sink.count(), 0)
        self.assertEqual(self.row("actions")["state"], "inflight")
        with self.assertRaises(Denied):
            reopened.execute("op-1", 1, self.sink)
        self.assertEqual(reopened.reconcile("op-1", self.sink), "retryable")
        self.clock.now += 31
        epoch = reopened.activate("host-1", "run-1", "manual-after-reconciliation")
        reopened.execute("op-1", epoch, self.sink)
        self.assertEqual(self.sink.count(), 1)
        self.assertEqual(self.row("actions")["attempts"], 2)
        self.evidence.update(effect_count_before_recovery=0, effect_count_after_recovery=1,
                             recovered_action=self.row("actions"))

    def test_real_process_crash_after_effect_no_duplicate_and_three_callbacks(self):
        self.bind()
        self.grant()
        self.child("after_effect")
        self.assertEqual(self.sink.count(), 1)
        reopened = Controller(self.db, clock=self.clock)
        self.assertEqual(self.row("actions")["state"], "inflight")
        receipt = self.sink.query("action", "op-1")
        for _ in range(3):
            self.assertEqual(reopened.callback("op-1", receipt, self.sink), "settled")
        self.assertEqual(self.sink.count(), 1)
        self.assertEqual(self.row("run_refs")["spent"], 100)
        self.assertEqual(len(reopened.inspect()["outbox"]), 1)
        self.evidence.update(callbacks=3, effect_count=1, recovered_action=self.row("actions"))

    def test_unknown_receipt_unavailable_never_blind_resends(self):
        self.bind()
        self.grant()
        self.child("after_effect")
        unavailable = PersistentSink(self.sink_path, query_available=False)
        reopened = Controller(self.db, clock=self.clock)
        self.assertEqual(reopened.reconcile("op-1", unavailable), "unknown")
        self.clock.now += 31
        epoch = reopened.activate("host-1", "run-1", "manual")
        for _ in range(3):
            with self.assertRaises(Denied):
                reopened.execute("op-1", epoch, self.sink)
        with self.assertRaises(Denied):
            reopened.finish("host-1", "run-1")
        self.assertEqual(self.sink.count(), 1)
        self.assertEqual(self.row("run_refs")["held"], 100)
        self.evidence.update(state="unknown", held_cents=100, effect_count=1)

    def test_forged_callback_rejected(self):
        epoch = self.setup_action()
        with self.assertRaises(Denied):
            self.control.callback("op-1", {"status": "applied", "cost_cents": 0}, self.sink)
        self.assertEqual(self.row("actions")["state"], "prepared")
        self.assertEqual(self.sink.count(), 0)

    def test_cancel_ack_blocks_old_worker_and_new_submissions(self):
        epoch = self.setup_action()
        cancel_epoch = self.control.request_cancel("host-1", "run-1")
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, self.sink)
        with self.assertRaises(Denied):
            self.prepare(epoch, key="after-cancel", cost=0)
        with self.assertRaises(Denied):
            self.control.acknowledge_stop("host-1", "run-1", epoch, "stale-ack")
        self.control.acknowledge_stop("host-1", "run-1", cancel_epoch, "synthetic-executor-stopped")
        self.control.finish("host-1", "run-1")
        self.assertEqual(self.row("run_refs")["gate"], "stopped")
        self.assertEqual(self.sink.count(), 0)
        self.evidence.update(ack=True, effects_after_cancel=0, gate="stopped")

    def test_cancel_without_ack_retains_unconfirmed_and_budget(self):
        epoch = self.setup_action()
        self.control.request_cancel("host-1", "run-1")
        reopened = Controller(self.db, clock=self.clock)
        with self.assertRaises(Denied):
            reopened.finish("host-1", "run-1")
        with self.assertRaises(Denied):
            reopened.activate("host-1", "run-1", "manual")
        with self.assertRaises(Denied):
            self.control.execute("op-1", epoch, self.sink)
        self.assertEqual(self.row("run_refs")["gate"], "cancel_requested")
        self.assertEqual(self.row("run_refs")["held"], 100)
        self.assertEqual(self.sink.count(), 0)
        self.evidence.update(ack=False, gate="cancel_requested", held_cents=100, effects_after_cancel=0)

    def test_cancel_unknown_effect_requires_reconciliation_before_release(self):
        self.bind()
        self.grant()
        self.child("after_effect")
        cancel_epoch = self.control.request_cancel("host-1", "run-1")
        self.control.acknowledge_stop("host-1", "run-1", cancel_epoch, "synthetic-stop-proof")
        with self.assertRaises(Denied):
            self.control.finish("host-1", "run-1")
        self.assertEqual(self.control.reconcile("op-1", self.sink), "settled")
        self.control.finish("host-1", "run-1")
        self.assertEqual(self.sink.count(), 1)
        self.assertEqual(self.row("run_refs")["spent"], 100)
        self.evidence.update(effect_preceded_cancel=1, effects_after_cancel=0, spent_cents=100)

    def test_cancel_before_effect_crash_reconciles_to_cancelled(self):
        self.bind()
        self.grant()
        self.child("before_effect")
        cancel_epoch = self.control.request_cancel("host-1", "run-1")
        self.control.acknowledge_stop("host-1", "run-1", cancel_epoch, "synthetic-stop-proof")
        self.assertEqual(self.control.reconcile("op-1", self.sink), "cancelled")
        self.control.finish("host-1", "run-1")
        self.assertEqual(self.row("run_refs")["allocated"], 0)
        self.assertEqual(self.sink.count(), 0)

    def test_submit_cancel_and_revoke_linearize_at_writer_lock(self):
        epoch = self.setup_action(reserve=200)
        self.prepare(epoch, key="op-2")
        entered, release, cancellation_started = threading.Event(), threading.Event(), threading.Event()
        underlying_apply = self.sink.apply
        def paused_apply(*args):
            entered.set()
            if not release.wait(timeout=5):
                raise RuntimeError("test did not release sink")
            return underlying_apply(*args)
        def cancel_and_revoke():
            cancellation_started.set()
            self.control.revoke("grant-1")
            return self.control.request_cancel("host-1", "run-1")
        with patch.object(self.sink, "apply", paused_apply), ThreadPoolExecutor(max_workers=2) as pool:
            sending = pool.submit(self.control.execute, "op-1", epoch, self.sink)
            self.assertTrue(entered.wait(timeout=5))
            cancelling = pool.submit(cancel_and_revoke)
            self.assertTrue(cancellation_started.wait(timeout=5))
            release.set()
            self.assertEqual(sending.result(timeout=10)["status"], "applied")
            cancel_epoch = cancelling.result(timeout=10)
        with self.assertRaises(Denied):
            self.control.execute("op-2", epoch, self.sink)
        self.assertEqual(self.sink.count(), 1)
        self.evidence.update(effect_before_cancel_commit=1, effects_after_cancel_commit=0,
                             cancellation_epoch=cancel_epoch)

    def test_outbox_stable_key_survives_real_process_crash_after_delivery(self):
        epoch = self.setup_action()
        self.control.execute("op-1", epoch, self.sink)
        self.child("after_event")
        self.assertEqual(self.sink.count("event"), 1)
        reopened = Controller(self.db, clock=self.clock)
        self.assertEqual(reopened.dispatch_event("operation:op-1:settled", self.sink), "busy")
        self.clock.now += 31
        self.assertEqual(reopened.dispatch_event("operation:op-1:settled", self.sink), "delivered")
        self.assertEqual(reopened.dispatch_event("operation:op-1:settled", self.sink), "delivered")
        self.assertEqual(self.sink.count("event"), 1)
        self.assertEqual(self.row("outbox")["attempts"], 1)
        self.evidence.update(event_effect_count=1, outbox=self.row("outbox"))

    def test_outbox_known_failure_backoff_and_bounded_retries(self):
        epoch = self.setup_action()
        self.control.execute("op-1", epoch, self.sink)
        failing = PersistentSink(self.sink_path, fail_before=True)
        key = "operation:op-1:settled"
        for attempt in range(3):
            expected = "dead" if attempt == 2 else "pending"
            self.assertEqual(self.control.dispatch_event(key, failing), expected)
            if attempt < 2:
                self.assertEqual(self.control.dispatch_event(key, failing), "backoff")
            self.clock.now += 64
        self.assertEqual(self.control.dispatch_event(key, self.sink), "dead")
        self.assertEqual(self.sink.count("event"), 0)
        self.assertEqual(self.row("outbox")["attempts"], 3)
        self.evidence.update(event_effect_count=0, max_attempts=3, outbox=self.row("outbox"))

    def test_outbox_unknown_receipt_not_replayed(self):
        epoch = self.setup_action()
        self.control.execute("op-1", epoch, self.sink)
        self.child("after_event")
        self.clock.now += 31
        unavailable = PersistentSink(self.sink_path, query_available=False)
        for _ in range(3):
            self.assertEqual(self.control.dispatch_event("operation:op-1:settled", unavailable), "unknown")
        self.assertEqual(self.sink.count("event"), 1)
        self.assertEqual(self.row("outbox")["attempts"], 1)
        self.evidence.update(event_effect_count=1, outbox_state="inflight", send_attempts=1)


def tearDownModule():
    try:
        (ROOT / "test-runs").rmdir()
    except OSError:
        pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
