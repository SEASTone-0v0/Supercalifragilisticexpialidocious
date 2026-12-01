"""Offline synthetic memory adapter. No network, Host, or Hindsight integration.

Trusted bootstrap supplies policy path + pinned SHA256 and binds the principal ID.
Caller-provided role/permission claims are deliberately not part of this API.
This in-process contract is NOT an OS/user authentication or isolation boundary.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid


class Denied(Exception):
    """Authorization rejected, with no document payload."""


class IntegrityError(Exception):
    """State unavailable/untrusted: fail closed, never interpret as empty memory."""


class NotFound(Exception):
    """Authorized lookup has no current document/page."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def identifier(value):
    # Opaque IDs, never filesystem paths, project display names, or routing prefixes.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value):
        raise Denied("invalid-identifier")
    return value


@contextmanager
def sqlite_store(path):
    """sqlite3.Connection.__exit__ commits but does NOT close; close explicitly."""
    db = sqlite3.connect(path)
    try:
        with db:
            yield db
    finally:
        db.close()


class RecordingSink:
    """In-memory local pretend-cloud sink; does not contain any transport code."""
    def __init__(self):
        self.requests = []

    def emit(self, payload):
        self.requests.append(dict(payload))

    def captures(self, marker):
        return sum(marker in canonical(item) for item in self.requests)


class Adapter:
    """Trusted control plane ONLY; expose bind() results, never this object, to workers."""
    SCHEMA = "offline-memory-v1"
    ZERO = "0" * 64

    def __init__(self, root, policy_path, policy_sha256, *, sink=None, maintenance=False):
        # All paths are trusted bootstrap inputs, NOT worker-request arguments.
        self.root = Path(root).resolve()
        self.policy_path = Path(policy_path).resolve()
        self.policy_sha256 = policy_sha256
        self.sink = sink if sink is not None else RecordingSink()
        self._policy()  # reject unknown/unpinned configuration before opening storage
        self.db_path = self.root / "documents.sqlite3"
        self.ledger_path = self.root / "deletions.sqlite3"
        self.anchor_path = self.root / "deletion-anchor.json"
        self.mutex_path = self.root / "state.lock"
        self.backup_dir = self.root / "backups"
        if not maintenance:
            with self._transaction():
                pass  # replay has committed before constructor returns

    def bind(self, principal):
        """TRUSTED bootstrap only: return an immutable-identity worker request handle.

        Do not expose this Adapter/control plane or bind() to untrusted requests.
        Binding is not authentication; the caller must already have verified identity.
        """
        identifier(principal)
        if principal not in self._policy()["principals"]:
            raise Denied("unknown-principal")
        return _BoundSession(self, principal)

    def _policy(self):
        try:
            raw = self.policy_path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != self.policy_sha256:
                raise ValueError("policy-pin")
            p = json.loads(raw)
            if p["schema"] != self.SCHEMA or len(bytes.fromhex(p["synthetic_integrity_key_hex"])) != 32:
                raise ValueError("policy-schema")
            if not isinstance(p["principals"], dict) or not isinstance(p["projects"], dict):
                raise ValueError("policy-shape")
            for project_id in p["projects"]:
                identifier(project_id)
            for principal, rule in p["principals"].items():
                identifier(principal)
                if rule["role"] not in ("worker", "manager"):
                    raise ValueError("role")
                if not set(rule["projects"]) <= set(p["projects"]):
                    raise ValueError("projects")
                if not set(rule["classes"]) <= {"work-approved", "local-profile", "secret"}:
                    raise ValueError("classes")
            seen = set()
            for doc in p["approved_documents"]:
                key = (identifier(doc["project_id"]), identifier(doc["doc_id"]), identifier(doc["version"]))
                if key in seen or key[0] not in p["projects"]:
                    raise ValueError("document-identity")
                seen.add(key)
                if doc["classification"] not in ("work-approved", "local-profile", "secret"):
                    raise ValueError("classification")
                if not re.fullmatch(r"[0-9a-f]{64}", doc["sha256"]):
                    raise ValueError("document-hash")
            return p
        except (OSError, ValueError, KeyError, TypeError, Denied) as exc:
            raise IntegrityError("untrusted-policy") from exc

    @classmethod
    def provision(cls, root, policy_path, policy_sha256):
        """Trusted installation ONLY; refuses existing files, never repairs missing ledgers."""
        obj = cls(root, policy_path, policy_sha256, maintenance=True)
        obj.root.mkdir(parents=True, exist_ok=True)
        if any(obj.root.iterdir()):
            raise IntegrityError("provision-requires-empty-directory")
        obj.backup_dir.mkdir()
        obj.mutex_path.write_bytes(b"L")
        store_id = str(uuid.uuid4())
        with sqlite_store(obj.db_path) as db:
            db.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE documents(project_id TEXT NOT NULL, doc_id TEXT NOT NULL,
                    version TEXT NOT NULL, classification TEXT NOT NULL, sha256 TEXT NOT NULL,
                    body TEXT NOT NULL, PRIMARY KEY(project_id,doc_id,version));
                CREATE TABLE pages(page_id TEXT PRIMARY KEY, project_id TEXT NOT NULL);
                CREATE TABLE page_sources(page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
                    project_id TEXT NOT NULL, doc_id TEXT NOT NULL, version TEXT NOT NULL,
                    sha256 TEXT NOT NULL, PRIMARY KEY(page_id,project_id,doc_id,version));
                CREATE TABLE cache(page_id TEXT PRIMARY KEY REFERENCES pages(page_id) ON DELETE CASCADE,
                    body TEXT NOT NULL);
            """)
            db.executemany("INSERT INTO meta VALUES(?,?)", [("schema", cls.SCHEMA), ("store_id", store_id)])
        with sqlite_store(obj.ledger_path) as ledger:
            ledger.executescript("""
                CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE events(seq INTEGER PRIMARY KEY, payload TEXT NOT NULL, mac TEXT NOT NULL);
            """)
            ledger.executemany("INSERT INTO meta VALUES(?,?)", [("schema", cls.SCHEMA), ("store_id", store_id)])
        obj._write_anchor({"schema": cls.SCHEMA, "store_id": store_id,
                           "seq": 0, "head": cls.ZERO, "gate": "open"})
        return cls(root, policy_path, policy_sha256)

    def _mac(self, text, policy=None):
        p = policy if policy is not None else self._policy()
        return hmac.new(bytes.fromhex(p["synthetic_integrity_key_hex"]), text.encode("utf-8"), hashlib.sha256).hexdigest()

    def _write_anchor(self, anchor):
        signed = dict(anchor)
        signed["signature"] = self._mac(canonical(anchor))
        temp = self.root / "deletion-anchor.pending"
        with temp.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(canonical(signed) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, self.anchor_path)

    def _connect(self, path):
        if not path.is_file():
            raise IntegrityError("required-state-missing")
        # rw (not rwc): a missing database must never become an empty database.
        db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            return db
        except BaseException:
            db.close()
            raise

    def _validate_ledger(self, ledger, policy, require_open):
        if ledger.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise IntegrityError("ledger-corrupt")
        meta = dict(ledger.execute("SELECT key,value FROM meta"))
        signed = json.loads(self.anchor_path.read_text(encoding="utf-8"))
        signature = signed.pop("signature")
        if not hmac.compare_digest(signature, self._mac(canonical(signed), policy)):
            raise IntegrityError("anchor-tampered")
        if (set(signed) != {"schema", "store_id", "seq", "head", "gate"}
                or signed["schema"] != self.SCHEMA or meta.get("schema") != self.SCHEMA
                or meta.get("store_id") != signed["store_id"] or signed["gate"] not in ("open", "closed")):
            raise IntegrityError("ledger-identity")
        events, previous = [], self.ZERO
        for index, row in enumerate(ledger.execute("SELECT seq,payload,mac FROM events ORDER BY seq"), 1):
            payload = json.loads(row["payload"])
            if (row["seq"] != index or payload["seq"] != index or payload["scope"] != "all-versions"
                    or row["payload"] != canonical(payload)
                    or not hmac.compare_digest(row["mac"], self._mac(previous + row["payload"], policy))):
                raise IntegrityError("ledger-chain")
            identifier(payload["project_id"])
            identifier(payload["doc_id"])
            if not payload["versions"] or payload["project_id"] not in policy["projects"]:
                raise IntegrityError("ledger-event")
            previous = row["mac"]
            events.append(payload)
        if signed["seq"] != len(events) or signed["head"] != previous:
            raise IntegrityError("ledger-incomplete-or-rolled-back")
        if require_open and signed["gate"] != "open":
            raise IntegrityError("recovery-required")
        return signed, events

    @contextmanager
    def _state_mutex(self):
        """Cross-process OS file lock survives SQLite COMMIT-to-anchor update gaps.

        The lock file is independent of backups/ledger and never recreated at runtime.
        OS releases the lock on process exit; persistent quarantine remains in anchor.
        """
        try:
            with self.mutex_path.open("r+b") as lock:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    if os.name == "nt":
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        except OSError as exc:
            raise IntegrityError("state-mutex-unavailable") from exc

    @contextmanager
    def _locked(self, *, require_open=True):
        with self._state_mutex():
            ledger = None
            try:
                policy = self._policy()
                ledger = self._connect(self.ledger_path)
                # Keep the independent OS mutex even across explicit ledger.commit().
                ledger.execute("BEGIN IMMEDIATE")
                anchor, events = self._validate_ledger(ledger, policy, require_open)
                yield ledger, anchor, events, policy
                ledger.commit()
            except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
                raise IntegrityError("storage-or-ledger-failed") from exc
            finally:
                if ledger is not None:
                    ledger.close()

    def _replay(self, db, anchor, events):
        meta = dict(db.execute("SELECT key,value FROM meta"))
        if meta.get("schema") != self.SCHEMA or meta.get("store_id") != anchor["store_id"]:
            raise IntegrityError("backup-store-mismatch")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise IntegrityError("documents-corrupt")
        revoked = {(event["project_id"], event["doc_id"]) for event in events}
        # Always replay; never trust an old backup's own 'already applied' watermark.
        for project_id, doc_id in revoked:
            db.execute("DELETE FROM documents WHERE project_id=? AND doc_id=?", (project_id, doc_id))
        for page in db.execute("SELECT page_id FROM pages").fetchall():
            sources = db.execute("SELECT * FROM page_sources WHERE page_id=?", (page[0],)).fetchall()
            stale = not sources
            for source in sources:
                doc = db.execute("SELECT sha256 FROM documents WHERE project_id=? AND doc_id=? AND version=?",
                                 (source["project_id"], source["doc_id"], source["version"])).fetchone()
                stale |= doc is None or doc[0] != source["sha256"]
            if stale:
                # FK cascade removes all provenance references AND persisted cache first.
                db.execute("DELETE FROM pages WHERE page_id=?", (page[0],))
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise IntegrityError("dangling-reference")

    @contextmanager
    def _transaction(self):
        with self._locked() as (ledger, anchor, events, policy):
            db = self._connect(self.db_path)
            try:
                db.execute("BEGIN IMMEDIATE")
                self._replay(db, anchor, events)
                yield db, events, policy
                db.commit()
            finally:
                db.close()

    def _authorize(self, policy, principal, project_id, operation, classification=None, destination="local"):
        if destination not in ("local", "cloud"):
            raise Denied("unknown-destination")
        rule = policy["principals"].get(principal) if isinstance(principal, str) else None
        if rule is None:
            raise Denied("unknown-principal")
        if project_id not in policy["projects"] or project_id not in rule["projects"]:
            raise Denied("project-not-allowed")
        if operation not in rule["operations"]:
            raise Denied("operation-not-allowed")
        if operation in ("delete", "backup", "restore", "recover") and rule["role"] != "manager":
            raise Denied("manager-required")
        if classification is not None:
            if classification not in rule["classes"]:
                raise Denied("classification-not-allowed")
            if destination == "cloud" and classification != "work-approved":
                raise Denied("local-only-classification")

    def _manager(self, policy, principal, operation):
        # Administrative storage operations can expose all projects in the installation.
        for project_id in policy["projects"]:
            self._authorize(policy, principal, project_id, operation)

    def _approved(self, policy, project_id, doc_id, version):
        for item in policy["approved_documents"]:
            if (item["project_id"], item["doc_id"], item["version"]) == (project_id, doc_id, version):
                return item
        raise Denied("document-version-not-approved")

    def _document(self, db, policy, principal, project_id, doc_id, version, operation, destination):
        self._authorize(policy, principal, project_id, operation, destination=destination)
        row = db.execute("SELECT * FROM documents WHERE project_id=? AND doc_id=? AND version=?",
                         (project_id, identifier(doc_id), identifier(version))).fetchone()
        if row is None:
            raise NotFound("no-current-document")
        approved = self._approved(policy, project_id, doc_id, version)
        if (row["classification"] != approved["classification"] or row["sha256"] != approved["sha256"]
                or sha256(row["body"]) != approved["sha256"]):
            raise IntegrityError("document-metadata-or-content-tampered")
        self._authorize(policy, principal, project_id, operation, row["classification"], destination)
        return row

    def import_document(self, principal, project_id, doc_id, version, body):
        """Classification/hash come from pinned approval catalog, NOT this request."""
        with self._transaction() as (db, events, policy):
            self._authorize(policy, principal, project_id, "import")
            identifier(doc_id)
            identifier(version)
            if any((e["project_id"], e["doc_id"]) == (project_id, doc_id) for e in events):
                raise Denied("document-identity-revoked-all-versions")
            approved = self._approved(policy, project_id, doc_id, version)
            self._authorize(policy, principal, project_id, "import", approved["classification"])
            if not isinstance(body, str) or sha256(body) != approved["sha256"]:
                raise Denied("content-not-approved")
            db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?,?)",
                       (project_id, doc_id, version, approved["classification"], approved["sha256"], body))

    def read_document(self, principal, project_id, doc_id, version, *, destination="local"):
        with self._transaction() as (db, events, policy):
            return self._document(db, policy, principal, project_id, doc_id, version, "read", destination)["body"]

    def export_document(self, principal, project_id, doc_id, version, *, destination):
        with self._transaction() as (db, events, policy):
            row = self._document(db, policy, principal, project_id, doc_id, version, "export", destination)
            payload = {"kind": "document", "destination": destination, "project_id": project_id,
                       "doc_id": doc_id, "version": version, "body": row["body"]}
            self.sink.emit(payload)  # local capture only; authorization/replay precedes emission
            return {"sha256": row["sha256"], "destination": destination}

    def create_page(self, principal, project_id, page_id, sources):
        """Deterministic synthetic derivative; arbitrary caller-written page payloads forbidden."""
        identifier(page_id)
        if not isinstance(sources, list) or not sources or any(len(s) != 3 for s in sources):
            raise Denied("exact-versioned-sources-required")
        with self._transaction() as (db, events, policy):
            self._authorize(policy, principal, project_id, "derive")
            rows = [self._document(db, policy, principal, *source, "read", "local") for source in sources]
            db.execute("INSERT INTO pages VALUES(?,?)", (page_id, project_id))
            db.executemany("INSERT INTO page_sources VALUES(?,?,?,?,?)",
                           [(page_id, r["project_id"], r["doc_id"], r["version"], r["sha256"]) for r in rows])
            db.execute("INSERT INTO cache VALUES(?,?)", (page_id, "\n".join(r["body"] for r in rows)))

    def _page(self, db, policy, principal, project_id, page_id, operation, destination):
        self._authorize(policy, principal, project_id, operation, destination=destination)
        page = db.execute("SELECT project_id FROM pages WHERE page_id=?", (identifier(page_id),)).fetchone()
        if page is None:
            raise NotFound("no-current-page")
        if page[0] != project_id:
            raise Denied("page-project-mismatch")
        sources = db.execute("SELECT * FROM page_sources WHERE page_id=? ORDER BY rowid", (page_id,)).fetchall()
        if not sources:
            raise IntegrityError("page-without-provenance")
        # Check EVERY source on EVERY read/export, including cache hits.
        rows = [self._document(db, policy, principal, s["project_id"], s["doc_id"], s["version"], operation, destination)
                for s in sources]
        for source, row in zip(sources, rows):
            if source["sha256"] != row["sha256"]:
                raise IntegrityError("page-source-version-changed")
        body = "\n".join(row["body"] for row in rows)
        cache = db.execute("SELECT body FROM cache WHERE page_id=?", (page_id,)).fetchone()
        if cache is None or cache[0] != body:
            raise IntegrityError("page-cache-tampered")
        return body

    def read_page(self, principal, project_id, page_id, *, destination="local"):
        with self._transaction() as (db, events, policy):
            return self._page(db, policy, principal, project_id, page_id, "read", destination)

    def export_page(self, principal, project_id, page_id, *, destination):
        with self._transaction() as (db, events, policy):
            body = self._page(db, policy, principal, project_id, page_id, "export", destination)
            self.sink.emit({"kind": "page", "destination": destination, "project_id": project_id,
                            "page_id": page_id, "body": body})
            return {"sha256": sha256(body), "destination": destination}

    def delete_document(self, principal, project_id, doc_id):
        """Manager-only, revoke stable identity across ALL revisions before purging content."""
        identifier(doc_id)
        with self._locked() as (ledger, anchor, events, policy):
            self._authorize(policy, principal, project_id, "delete")
            if any((e["project_id"], e["doc_id"]) == (project_id, doc_id) for e in events):
                return  # retry idempotent; future reads still replay all entries
            db = self._connect(self.db_path)
            try:
                self._replay_transaction(db, anchor, events)
                versions = [dict(row) for row in db.execute(
                    "SELECT version,sha256 FROM documents WHERE project_id=? AND doc_id=? ORDER BY version",
                    (project_id, doc_id))]
                if not versions:
                    raise NotFound("no-current-document")
                event = {"seq": anchor["seq"] + 1, "project_id": project_id, "doc_id": doc_id,
                         "scope": "all-versions", "versions": versions, "actor": principal, "at": now()}
                payload = canonical(event)
                mac = self._mac(anchor["head"] + payload, policy)
                ledger.execute("INSERT INTO events VALUES(?,?,?)", (event["seq"], payload, mac))
                ledger.commit()  # deletion durable before deleting any original/derivative/cache
                # Crash here yields anchor mismatch -> fail closed, never empty-ledger fallback.
                anchor.update(seq=event["seq"], head=mac, gate="closed")
                self._write_anchor(anchor)
                # Reopen SQLite transaction; the independent OS mutex never released.
                ledger.execute("BEGIN IMMEDIATE")
                anchor, events = self._validate_ledger(ledger, policy, False)
                self._replay_transaction(db, anchor, events)
                anchor["gate"] = "open"
                self._write_anchor(anchor)
            finally:
                db.close()

    def _replay_transaction(self, db, anchor, events):
        db.execute("BEGIN IMMEDIATE")
        try:
            self._replay(db, anchor, events)
            db.commit()
        except BaseException:
            db.rollback()
            raise

    def backup(self, principal, name):
        """Trusted local SQLite backup, addressed by a simple ID (no arbitrary file IO)."""
        identifier(name)
        with self._locked() as (ledger, anchor, events, policy):
            self._manager(policy, principal, "backup")
            target = self.backup_dir / (name + ".sqlite3")
            if target.exists():
                raise Denied("backup-already-exists")
            db = self._connect(self.db_path)
            try:
                self._replay_transaction(db, anchor, events)
                with sqlite_store(target) as dest:
                    db.backup(dest)
            finally:
                db.close()
            return {"name": name, "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}

    def restore(self, principal, name):
        identifier(name)
        with self._locked() as (ledger, anchor, events, policy):
            self._manager(policy, principal, "restore")
            source = self._connect(self.backup_dir / (name + ".sqlite3"))
            db = None
            try:
                anchor["gate"] = "closed"
                self._write_anchor(anchor)  # persistent quarantine BEFORE copying an old DB
                db = self._connect(self.db_path)
                source.backup(db)
                self._replay_transaction(db, anchor, events)
                anchor["gate"] = "open"
                self._write_anchor(anchor)  # only after purge commit succeeds
            finally:
                source.close()
                if db is not None:
                    db.close()

    def recover(self, principal):
        """Explicit manager maintenance; cannot repair/ignore a missing or damaged ledger."""
        with self._locked(require_open=False) as (ledger, anchor, events, policy):
            self._manager(policy, principal, "recover")
            db = self._connect(self.db_path)
            try:
                self._replay_transaction(db, anchor, events)
                anchor["gate"] = "open"
                self._write_anchor(anchor)
            finally:
                db.close()


class _BoundSession:
    """Worker request surface: no bind, principal, role or permission request fields.

    Private Python members are not an OS security boundary or a reflection sandbox.
    Only a trusted gateway may retain the underlying Adapter and create sessions.
    """
    __slots__ = ("_adapter", "_principal")

    def __init__(self, adapter, principal):
        object.__setattr__(self, "_adapter", adapter)
        object.__setattr__(self, "_principal", principal)

    def __setattr__(self, name, value):
        raise AttributeError("bound-session-is-immutable")

    def import_document(self, project_id, doc_id, version, body):
        return self._adapter.import_document(self._principal, project_id, doc_id, version, body)

    def read_document(self, project_id, doc_id, version, *, destination="local"):
        return self._adapter.read_document(self._principal, project_id, doc_id, version, destination=destination)

    def export_document(self, project_id, doc_id, version, *, destination):
        return self._adapter.export_document(self._principal, project_id, doc_id, version, destination=destination)

    def create_page(self, project_id, page_id, sources):
        return self._adapter.create_page(self._principal, project_id, page_id, sources)

    def read_page(self, project_id, page_id, *, destination="local"):
        return self._adapter.read_page(self._principal, project_id, page_id, destination=destination)

    def export_page(self, project_id, page_id, *, destination):
        return self._adapter.export_page(self._principal, project_id, page_id, destination=destination)

    def delete_document(self, project_id, doc_id):
        return self._adapter.delete_document(self._principal, project_id, doc_id)

    def backup(self, name):
        return self._adapter.backup(self._principal, name)

    def restore(self, name):
        return self._adapter.restore(self._principal, name)

    def recover(self):
        return self._adapter.recover(self._principal)
