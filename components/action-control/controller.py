"""Offline subordinate action controller. No Host API, task state, network or secrets.

Trust boundary: the caller/SQLite files and supplied clock are trusted. The only
executor is PersistentSink, an independent SQLite synthetic-effects database.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time
import uuid


class Denied(RuntimeError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 512


# Non-configurable schema/safety ceilings; deployed configuration is policy.json.
SAFETY_CEILINGS = {
    "schema_version": 1, "task_budget_cents": 2000, "daily_budget_cents": 5000,
    "day_timezone": "Asia/Shanghai", "max_active_tasks": 2,
    "max_active_per_account": 1, "short_timeout_seconds": 180,
    "file_timeout_seconds": 1200, "max_retries": 2, "lease_seconds": 30,
    "outbox_max_attempts": 3, "allowed_actions": ["synthetic_increment"],
    "allowed_resource_prefix": "synthetic://local/",
    "storage_subdirectory": "test-runs", "notification_mode": "local_outbox_only",
    "external_notifications_enabled": False, "quiet_hours": None,
}


def validate_policy(policy):
    if type(policy) is not dict or set(policy) != set(SAFETY_CEILINGS):
        raise Denied("policy: exact schema keys required")
    for key in ("schema_version", "task_budget_cents", "daily_budget_cents",
                "max_active_tasks", "max_active_per_account", "short_timeout_seconds",
                "file_timeout_seconds", "max_retries", "lease_seconds",
                "outbox_max_attempts"):
        if not integer(policy[key]) or policy[key] > SAFETY_CEILINGS[key]:
            raise Denied("policy: invalid integer/upper bound: " + key)
        if key != "max_retries" and policy[key] == 0:
            raise Denied("policy: zero not allowed: " + key)
    for key in ("schema_version", "day_timezone", "max_active_per_account",
                "allowed_actions", "allowed_resource_prefix", "storage_subdirectory",
                "notification_mode", "external_notifications_enabled", "quiet_hours"):
        if type(policy[key]) is not type(SAFETY_CEILINGS[key]) or policy[key] != SAFETY_CEILINGS[key]:
            raise Denied("policy: unsupported value: " + key)
    if policy["daily_budget_cents"] < policy["task_budget_cents"]:
        raise Denied("policy: daily limit below task limit")
    return json.loads(canonical(policy))


def load_policy(path):
    def no_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise Denied("policy: duplicate JSON key")
            result[key] = value
        return result
    return validate_policy(json.loads(Path(path).read_text(encoding="utf-8"),
                                      object_pairs_hook=no_duplicates))


DEFAULT_POLICY = load_policy(Path(__file__).with_name("policy.json"))
STORAGE_ROOT = Path(__file__).resolve().parent / "test-runs"


def confined_path(path):
    resolved = Path(path).resolve()
    relative = resolved.relative_to(STORAGE_ROOT.resolve()) if resolved.is_relative_to(STORAGE_ROOT.resolve()) else None
    if relative is None or len(relative.parts) < 2 or not resolved.parent.is_dir():
        raise Denied("storage requires an existing isolated run directory below control/test-runs")
    return str(resolved)


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()  # sqlite3.Connection.__exit__ commits but DOES NOT close.


def shanghai_day(stamp):
    # Asia/Shanghai has fixed UTC+08 for the supported contemporary date range.
    # No system tzdata dependency on Windows; no host timezone or naive dates.
    return datetime.fromtimestamp(stamp, timezone(timedelta(hours=8))).date().isoformat()


def connect(path):
    db = sqlite3.connect(confined_path(path), timeout=10, isolation_level=None, factory=ClosingConnection)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    db.execute("PRAGMA synchronous=FULL")
    return db


@contextmanager
def transaction(path):
    db = connect(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS policies(version TEXT PRIMARY KEY, snapshot TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS run_refs(
 task_id TEXT NOT NULL, run_id TEXT NOT NULL, input_hash TEXT NOT NULL,
 policy_version TEXT NOT NULL REFERENCES policies(version), account TEXT NOT NULL,
 kind TEXT NOT NULL, day TEXT NOT NULL, held INTEGER NOT NULL CHECK(held>=0),
 spent INTEGER NOT NULL DEFAULT 0 CHECK(spent>=0), allocated INTEGER NOT NULL DEFAULT 0,
 gate TEXT NOT NULL DEFAULT 'inactive', epoch INTEGER NOT NULL DEFAULT 0,
 owner TEXT, lease_expiry REAL NOT NULL DEFAULT 0, started REAL, deadline REAL,
 activation_ref TEXT, stop_proof TEXT, PRIMARY KEY(task_id,run_id));
CREATE TABLE IF NOT EXISTS grants(
 grant_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, run_id TEXT NOT NULL,
 input_hash TEXT NOT NULL, target TEXT NOT NULL, policy_version TEXT NOT NULL,
 action TEXT NOT NULL, resource TEXT NOT NULL, expiry REAL NOT NULL,
 revoked INTEGER NOT NULL DEFAULT 0, authorization_ref TEXT NOT NULL,
 FOREIGN KEY(task_id,run_id) REFERENCES run_refs(task_id,run_id));
CREATE TABLE IF NOT EXISTS actions(
 operation_key TEXT PRIMARY KEY, task_id TEXT NOT NULL, run_id TEXT NOT NULL,
 grant_id TEXT NOT NULL REFERENCES grants(grant_id), parameters TEXT NOT NULL,
 fingerprint TEXT NOT NULL, quote INTEGER NOT NULL CHECK(quote>=0),
 state TEXT NOT NULL DEFAULT 'prepared', attempts INTEGER NOT NULL DEFAULT 0,
 dispatch_epoch INTEGER, receipt TEXT,
 FOREIGN KEY(task_id,run_id) REFERENCES run_refs(task_id,run_id));
CREATE TABLE IF NOT EXISTS outbox(
 event_key TEXT PRIMARY KEY, payload TEXT NOT NULL, fingerprint TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 next_at REAL NOT NULL DEFAULT 0, claim TEXT, claim_expiry REAL NOT NULL DEFAULT 0);
"""


class PersistentSink:
    """Synthetic side effects only; own persistent database and idempotency receipts.

    A committed row IS a synthetic increment. No network/file processing adapter.
    query_available=False models an unavailable external receipt service.
    fail_before=True models a *known* rejection before any effect, never ambiguity.
    """
    def __init__(self, path, query_available=True, fail_before=False):
        self.path = confined_path(path)
        self.query_available = query_available
        self.fail_before = fail_before
        with connect(path) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS effects(
                kind TEXT NOT NULL, operation_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
                receipt TEXT NOT NULL, PRIMARY KEY(kind,operation_key))""")

    def apply(self, kind, key, digest, cost=0):
        if kind not in ("action", "event") or not integer(cost):
            raise Denied("invalid synthetic effect")
        with transaction(self.path) as db:
            old = db.execute("SELECT * FROM effects WHERE kind=? AND operation_key=?",
                             (kind, key)).fetchone()
            if old:
                if old["fingerprint"] != digest:
                    raise Denied("sink idempotency key parameter conflict")
                return json.loads(old["receipt"])
            if self.fail_before:
                return {"status": "not_applied"}
            receipt = {"status": "applied", "kind": kind, "operation_key": key,
                       "fingerprint": digest, "cost_cents": cost}
            db.execute("INSERT INTO effects VALUES(?,?,?,?)",
                       (kind, key, digest, canonical(receipt)))
            return receipt

    def query(self, kind, key):
        if not self.query_available:
            return {"status": "unavailable"}
        with connect(self.path) as db:
            row = db.execute("SELECT receipt FROM effects WHERE kind=? AND operation_key=?",
                             (kind, key)).fetchone()
        return json.loads(row[0]) if row else {"status": "not_found"}

    def count(self, kind="action"):
        with connect(self.path) as db:
            return db.execute("SELECT COUNT(*) FROM effects WHERE kind=?", (kind,)).fetchone()[0]


class Controller:
    def __init__(self, path, policy=None, clock=time.time):
        self.path = confined_path(path)
        self.policy = validate_policy(policy) if policy is not None else load_policy(Path(__file__).with_name("policy.json"))
        self.policy_version = fingerprint(self.policy)
        self.clock = clock
        self.owner = uuid.uuid4().hex  # Never adopted automatically after restart.
        with connect(path) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        with transaction(path) as db:
            db.execute("INSERT OR IGNORE INTO policies VALUES(?,?)",
                       (self.policy_version, canonical(self.policy)))

    def _require_sink(self, sink):
        # No duck-typed production callbacks/adapters while Host is not integrated.
        expected = str(Path(self.path).with_name("sink.sqlite"))
        if (type(sink) is not PersistentSink or confined_path(sink.path) != expected or
                expected == self.path):
            raise Denied("only bound sibling sink.sqlite PersistentSink is enabled; real adapters disabled")

    def _run(self, db, task_id, run_id, current_policy=True):
        row = db.execute("SELECT * FROM run_refs WHERE task_id=? AND run_id=?",
                         (task_id, run_id)).fetchone()
        if not row:
            raise Denied("unknown Host run reference")
        snapshot = db.execute("SELECT snapshot FROM policies WHERE version=?",
                              (row["policy_version"],)).fetchone()
        if not snapshot or fingerprint(validate_policy(json.loads(snapshot[0]))) != row["policy_version"]:
            raise Denied("policy snapshot integrity failure")
        if current_policy and row["policy_version"] != self.policy_version:
            raise Denied("run policy is pinned; new policy requires a new Host run reference")
        return row

    def _action(self, db, key):
        row = db.execute("SELECT * FROM actions WHERE operation_key=?", (key,)).fetchone()
        if not row:
            raise Denied("unknown operation_key")
        if fingerprint(json.loads(row["parameters"])) != row["fingerprint"]:
            raise Denied("action fingerprint integrity failure")
        return row

    def _gate(self, db, run, epoch):
        now = self.clock()
        if (run["gate"] != "active" or run["epoch"] != epoch or
                run["owner"] != self.owner or run["lease_expiry"] <= now):
            raise Denied("lease/gate/epoch/owner denied")
        if run["deadline"] <= now:
            raise Denied("wall clock deadline reached")
        if run["day"] != shanghai_day(now):
            raise Denied("day rollover: reconcile/finish, then obtain new Host run reference")

    def _grant(self, db, run, grant_id, params):
        g = db.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
        if not g or g["revoked"] or g["expiry"] <= self.clock():
            raise Denied("grant absent/expired/revoked")
        bindings = {"task_id": run["task_id"], "run_id": run["run_id"],
                    "input_hash": run["input_hash"], "policy_version": run["policy_version"],
                    "target": params["target"], "action": params["action"],
                    "resource": params["resource"]}
        if any(g[k] != v for k, v in bindings.items()):
            raise Denied("grant binding mismatch")
        if params["action"] not in self.policy["allowed_actions"]:
            raise Denied("action not permitted")
        if not params["resource"].startswith(self.policy["allowed_resource_prefix"]):
            raise Denied("resource outside synthetic allowlist")

    def bind_run(self, task_id, run_id, inputs, account, kind="short", reserve_cents=100):
        """Bind pre-existing Host IDs; reserve budget, never create/update Host tasks."""
        if not all(text(x) for x in (task_id, run_id, account)) or kind not in ("short", "file"):
            raise Denied("invalid Host references/account/kind")
        if not integer(reserve_cents, 1) or reserve_cents > self.policy["task_budget_cents"]:
            raise Denied("invalid reserve cents")
        now, digest = self.clock(), fingerprint(inputs)
        with transaction(self.path) as db:
            old = db.execute("SELECT * FROM run_refs WHERE task_id=? AND run_id=?", (task_id, run_id)).fetchone()
            if old:
                if (old["input_hash"], old["account"], old["kind"], old["policy_version"]) != (
                        digest, account, kind, self.policy_version):
                    raise Denied("Host run binding is immutable")
                return dict(old)
            task_total = db.execute("SELECT COALESCE(SUM(held+spent),0) FROM run_refs WHERE task_id=?",
                                    (task_id,)).fetchone()[0]
            day = shanghai_day(now)
            day_total = db.execute("SELECT COALESCE(SUM(held+spent),0) FROM run_refs WHERE day=?",
                                   (day,)).fetchone()[0]
            if task_total + reserve_cents > self.policy["task_budget_cents"]:
                raise Denied("task budget exhausted")
            if day_total + reserve_cents > self.policy["daily_budget_cents"]:
                raise Denied("daily budget exhausted")
            db.execute("""INSERT INTO run_refs(task_id,run_id,input_hash,policy_version,account,kind,day,held)
                          VALUES(?,?,?,?,?,?,?,?)""",
                       (task_id, run_id, digest, self.policy_version, account, kind, day, reserve_cents))
            return dict(self._run(db, task_id, run_id))

    def activate(self, task_id, run_id, activation_ref):
        """Explicit trusted caller authorization reference, NOT Host/goal authentication."""
        if not text(activation_ref):
            raise Denied("explicit activation reference required")
        now = self.clock()
        with transaction(self.path) as db:
            r = self._run(db, task_id, run_id)
            if r["gate"] not in ("inactive", "active"):
                raise Denied("cancelled/stopped run cannot reactivate")
            if r["lease_expiry"] > now:
                raise Denied("live lease: renew rather than reacquire")
            if r["day"] != shanghai_day(now) or (r["deadline"] is not None and r["deadline"] <= now):
                raise Denied("day/deadline exhausted")
            live = db.execute("SELECT * FROM run_refs WHERE lease_expiry>? AND gate IN ('active','cancel_requested')",
                              (now,)).fetchall()
            if any(x["task_id"] == task_id for x in live):
                raise Denied("task already active")
            if len({x["task_id"] for x in live}) >= self.policy["max_active_tasks"]:
                raise Denied("active task limit")
            if any(x["account"] == r["account"] for x in live):
                raise Denied("account already active")
            started = now if r["started"] is None else r["started"]
            deadline = started + self.policy[r["kind"] + "_timeout_seconds"]
            epoch = r["epoch"] + 1
            db.execute("""UPDATE run_refs SET gate='active',epoch=?,owner=?,lease_expiry=?,
                started=?,deadline=?,activation_ref=? WHERE task_id=? AND run_id=?""",
                       (epoch, self.owner, min(now + self.policy["lease_seconds"], deadline),
                        started, deadline, activation_ref, task_id, run_id))
            return epoch

    def renew(self, task_id, run_id, epoch):
        with transaction(self.path) as db:
            r = self._run(db, task_id, run_id)
            self._gate(db, r, epoch)
            db.execute("UPDATE run_refs SET lease_expiry=? WHERE task_id=? AND run_id=?",
                       (min(self.clock() + self.policy["lease_seconds"], r["deadline"]), task_id, run_id))

    def issue_grant(self, grant_id, task_id, run_id, target, action, resource, expiry, authorization_ref):
        if (not all(text(x) for x in (grant_id, target, action, resource, authorization_ref)) or
                type(expiry) not in (int, float) or not math.isfinite(expiry) or expiry <= self.clock()):
            raise Denied("invalid grant fields")
        with transaction(self.path) as db:
            r = self._run(db, task_id, run_id)
            if action not in self.policy["allowed_actions"] or not resource.startswith(self.policy["allowed_resource_prefix"]):
                raise Denied("unsupported action/resource")
            values = (grant_id, task_id, run_id, r["input_hash"], target, r["policy_version"],
                      action, resource, expiry, 0, authorization_ref)
            old = db.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
            if old:
                if tuple(old) != values:
                    raise Denied("grant IDs immutable; revoked grants cannot be reissued")
                return
            db.execute("INSERT INTO grants VALUES(?,?,?,?,?,?,?,?,?,?,?)", values)

    def revoke(self, grant_id):
        with transaction(self.path) as db:
            if db.execute("UPDATE grants SET revoked=1 WHERE grant_id=?", (grant_id,)).rowcount != 1:
                raise Denied("unknown grant")

    def prepare(self, key, task_id, run_id, grant_id, target, resource, payload, cost_cents,
                epoch, action="synthetic_increment"):
        if not all(text(x) for x in (key, grant_id, target, resource, action)) or not integer(cost_cents):
            raise Denied("invalid action fields/cents")
        params = {"task_id": task_id, "run_id": run_id, "grant_id": grant_id,
                  "target": target, "resource": resource, "action": action,
                  "payload": payload, "cost_cents": cost_cents}
        digest = fingerprint(params)  # epoch/attempt intentionally absent: stable operation identity.
        with transaction(self.path) as db:
            r = self._run(db, task_id, run_id)
            self._gate(db, r, epoch)
            self._grant(db, r, grant_id, params)
            old = db.execute("SELECT * FROM actions WHERE operation_key=?", (key,)).fetchone()
            if old:
                if old["fingerprint"] != digest:
                    raise Denied("operation_key reused with different parameters")
                return dict(old)
            if r["allocated"] + cost_cents > r["held"]:
                raise Denied("run reservation insufficient")
            db.execute("""INSERT INTO actions(operation_key,task_id,run_id,grant_id,parameters,fingerprint,quote)
                          VALUES(?,?,?,?,?,?,?)""",
                       (key, task_id, run_id, grant_id, canonical(params), digest, cost_cents))
            db.execute("UPDATE run_refs SET allocated=allocated+? WHERE task_id=? AND run_id=?",
                       (cost_cents, task_id, run_id))
            return dict(self._action(db, key))

    def execute(self, key, epoch, sink, crashpoint=None):
        """Durable intent first, then gate+synthetic effect under the same writer lock.

        Other cancel/revoke/reconcile calls serialize against this final gate.
        Crash at either boundary leaves inflight, which cannot execute again until
        receipt lookup resolves it. crashpoint is solely fault-injection in tests.
        """
        self._require_sink(sink)
        with transaction(self.path) as db:
            a = self._action(db, key)
            r = self._run(db, a["task_id"], a["run_id"])
            self._gate(db, r, epoch)
            self._grant(db, r, a["grant_id"], json.loads(a["parameters"]))
            if a["state"] == "settled":
                return json.loads(a["receipt"])
            if a["state"] not in ("prepared", "retryable"):
                raise Denied("unknown/inflight/cancelled: reconcile first, never blind resend")
            if a["attempts"] >= 1 + self.policy["max_retries"]:
                raise Denied("retry limit reached")
            db.execute("UPDATE actions SET state='inflight',attempts=attempts+1,dispatch_epoch=? WHERE operation_key=?",
                       (epoch, key))
        with transaction(self.path) as db:
            a = self._action(db, key)
            r = self._run(db, a["task_id"], a["run_id"])
            self._gate(db, r, epoch)
            self._grant(db, r, a["grant_id"], json.loads(a["parameters"]))
            if a["state"] != "inflight" or a["dispatch_epoch"] != epoch:
                raise Denied("dispatch fenced by reconciliation")
            if crashpoint == "before_effect":
                os._exit(71)
            receipt = sink.apply("action", key, a["fingerprint"], a["quote"])
            if crashpoint == "after_effect":
                os._exit(72)
            if receipt["status"] == "not_applied":
                db.execute("UPDATE actions SET state='retryable' WHERE operation_key=?", (key,))
                return receipt
            self._settle(db, a, receipt)
            return receipt

    def _settle(self, db, action, receipt):
        if (receipt.get("status") != "applied" or receipt.get("kind") != "action" or
                receipt.get("operation_key") != action["operation_key"] or
                receipt.get("fingerprint") != action["fingerprint"] or
                not integer(receipt.get("cost_cents")) or receipt["cost_cents"] > action["quote"]):
            raise Denied("receipt binding/cost mismatch; keep unresolved reservation")
        if action["state"] == "settled":
            if action["receipt"] != canonical(receipt):
                raise Denied("conflicting duplicate receipt")
            return
        if action["state"] not in ("inflight", "unknown"):
            raise Denied("receipt without durable in-flight intent")
        cost = receipt["cost_cents"]
        db.execute("UPDATE run_refs SET held=held-?,spent=spent+?,allocated=allocated-? WHERE task_id=? AND run_id=?",
                   (cost, cost, action["quote"], action["task_id"], action["run_id"]))
        db.execute("UPDATE actions SET state='settled',receipt=? WHERE operation_key=?",
                   (canonical(receipt), action["operation_key"]))
        self._event(db, "operation:" + action["operation_key"] + ":settled",
                    {"task_id": action["task_id"], "run_id": action["run_id"],
                     "operation_key": action["operation_key"], "receipt_hash": fingerprint(receipt)})

    def reconcile(self, key, sink):
        """Receipt queries are allowed after expiry/revoke/cancel; they never send."""
        self._require_sink(sink)
        with transaction(self.path) as db:
            a = self._action(db, key)
            self._run(db, a["task_id"], a["run_id"], current_policy=False)
            if a["state"] == "settled":
                return "settled"
            if a["state"] not in ("inflight", "unknown"):
                return a["state"]
            receipt = sink.query("action", key)
            if receipt["status"] == "applied":
                self._settle(db, a, receipt)
                return "settled"
            if receipt["status"] == "not_found":
                r = self._run(db, a["task_id"], a["run_id"], current_policy=False)
                state = "cancelled" if r["gate"] in ("cancel_requested", "stopped") else "retryable"
                db.execute("UPDATE actions SET state=? WHERE operation_key=?", (state, key))
                if state == "cancelled":
                    db.execute("UPDATE run_refs SET allocated=allocated-? WHERE task_id=? AND run_id=?",
                               (a["quote"], a["task_id"], a["run_id"]))
                return state
            db.execute("UPDATE actions SET state='unknown' WHERE operation_key=?", (key,))
            return "unknown"

    def callback(self, key, receipt, sink):
        # Untrusted callback payload is not sufficient evidence: query independent sink.
        self._require_sink(sink)
        if sink.query("action", key) != receipt:
            raise Denied("unverified callback")
        return self.reconcile(key, sink)

    def request_cancel(self, task_id, run_id):
        with transaction(self.path) as db:
            r = self._run(db, task_id, run_id, current_policy=False)
            if r["gate"] in ("cancel_requested", "stopped"):
                return r["epoch"]
            epoch = r["epoch"] + 1
            db.execute("UPDATE run_refs SET gate='cancel_requested',epoch=? WHERE task_id=? AND run_id=?",
                       (epoch, task_id, run_id))
            prepared = db.execute("SELECT COALESCE(SUM(quote),0) FROM actions WHERE task_id=? AND run_id=? AND state IN ('prepared','retryable')",
                                  (task_id, run_id)).fetchone()[0]
            db.execute("UPDATE actions SET state='cancelled' WHERE task_id=? AND run_id=? AND state IN ('prepared','retryable')",
                       (task_id, run_id))
            db.execute("UPDATE run_refs SET allocated=allocated-? WHERE task_id=? AND run_id=?",
                       (prepared, task_id, run_id))
            return epoch

    def acknowledge_stop(self, task_id, run_id, cancel_epoch, proof):
        """Trusted executor ACK, not an OS process-kill assertion."""
        if not text(proof):
            raise Denied("stop acknowledgement required")
        with transaction(self.path) as db:
            r = self._run(db, task_id, run_id, current_policy=False)
            if r["gate"] != "cancel_requested" or r["epoch"] != cancel_epoch:
                raise Denied("stale/invalid stop acknowledgement")
            db.execute("UPDATE run_refs SET gate='stopped',stop_proof=?,lease_expiry=0 WHERE task_id=? AND run_id=?",
                       (proof, task_id, run_id))

    def finish(self, task_id, run_id):
        """Release only resolved reservations. This does NOT mark a Host task done."""
        with transaction(self.path) as db:
            r = self._run(db, task_id, run_id, current_policy=False)
            if r["gate"] == "cancel_requested":
                raise Denied("stop unconfirmed: keep reservation")
            unresolved = db.execute("SELECT COUNT(*) FROM actions WHERE task_id=? AND run_id=? AND state NOT IN ('settled','cancelled')",
                                    (task_id, run_id)).fetchone()[0]
            if unresolved:
                raise Denied("unresolved actions: reconcile/cancel before release")
            db.execute("UPDATE run_refs SET held=0,gate='stopped',epoch=epoch+1,lease_expiry=0 WHERE task_id=? AND run_id=?",
                       (task_id, run_id))

    def _event(self, db, key, payload):
        encoded = canonical(payload)
        old = db.execute("SELECT fingerprint FROM outbox WHERE event_key=?", (key,)).fetchone()
        if old and old[0] != fingerprint(payload):
            raise Denied("event key conflict")
        db.execute("INSERT OR IGNORE INTO outbox(event_key,payload,fingerprint) VALUES(?,?,?)",
                   (key, encoded, fingerprint(payload)))

    def dispatch_event(self, key, sink, crashpoint=None):
        self._require_sink(sink)
        now, claim = self.clock(), uuid.uuid4().hex
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM outbox WHERE event_key=?", (key,)).fetchone()
            if not row:
                raise Denied("unknown event")
            if fingerprint(json.loads(row["payload"])) != row["fingerprint"]:
                raise Denied("event fingerprint mismatch")
            if row["state"] in ("delivered", "dead"):
                return row["state"]
            if row["state"] == "inflight":
                if row["claim_expiry"] > now:
                    return "busy"
                receipt = sink.query("event", key)
                if receipt["status"] == "applied":
                    if receipt["fingerprint"] != row["fingerprint"]:
                        raise Denied("event receipt mismatch")
                    db.execute("UPDATE outbox SET state='delivered' WHERE event_key=?", (key,))
                    return "delivered"
                # Unavailable -> retain unknown intent, never resend.
                if receipt["status"] != "not_found":
                    return "unknown"
                state = "dead" if row["attempts"] >= self.policy["outbox_max_attempts"] else "pending"
                db.execute("UPDATE outbox SET state=?,next_at=? WHERE event_key=?",
                           (state, now + min(2 ** row["attempts"], 60), key))
                return state
            if row["next_at"] > now:
                return "backoff"
            if row["attempts"] >= self.policy["outbox_max_attempts"]:
                db.execute("UPDATE outbox SET state='dead' WHERE event_key=?", (key,))
                return "dead"
            db.execute("UPDATE outbox SET state='inflight',attempts=attempts+1,claim=?,claim_expiry=? WHERE event_key=?",
                       (claim, now + self.policy["lease_seconds"], key))
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM outbox WHERE event_key=?", (key,)).fetchone()
            if row["state"] != "inflight" or row["claim"] != claim or row["claim_expiry"] <= self.clock():
                raise Denied("outbox claim fenced")
            receipt = sink.apply("event", key, row["fingerprint"])
            if crashpoint == "after_event":
                os._exit(73)
            state = "pending" if receipt["status"] == "not_applied" else "delivered"
            if state == "pending" and row["attempts"] >= self.policy["outbox_max_attempts"]:
                state = "dead"
            db.execute("UPDATE outbox SET state=?,next_at=? WHERE event_key=?",
                       (state, self.clock() + min(2 ** row["attempts"], 60), key))
            return state

    def inspect(self):
        """Local facts only; no Board columns or Host completion claims."""
        with connect(self.path) as db:
            return {table: [dict(row) for row in db.execute("SELECT * FROM " + table)]
                    for table in ("run_refs", "grants", "actions", "outbox", "policies")}
