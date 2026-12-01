"""Run offline unittest checks and write per-case timed/hash-bound evidence.

All runtime output stays under this module's artifacts directory. No network code.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import sqlite3
import sys
import time
import unittest
import uuid

from fixture_support import BASE
import test_adapter


def utc():
    return datetime.now(timezone.utc).isoformat()


class EvidenceResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.checks = []
        self.active = {}

    def startTest(self, test):
        self.active[test.id()] = {"id": test.id(), "started_at": utc(), "_tick": time.perf_counter(), "result": "PASS"}
        super().startTest(test)

    def addFailure(self, test, err):
        self.active[test.id()]["result"] = "FAIL"
        super().addFailure(test, err)

    def addError(self, test, err):
        self.active[test.id()]["result"] = "ERROR"
        super().addError(test, err)

    def addSkip(self, test, reason):
        self.active[test.id()].update(result="NOT_TESTED", reason=reason)
        super().addSkip(test, reason)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.active[test.id()]["result"] = "FAIL"
        super().addSubTest(test, subtest, err)

    def stopTest(self, test):
        row = self.active.pop(test.id())
        row["finished_at"] = utc()
        row["elapsed_seconds"] = round(time.perf_counter() - row.pop("_tick"), 6)
        row["synthetic_store"] = str(test.case_dir.relative_to(BASE)).replace("\\", "/") if hasattr(test, "case_dir") else None
        self.checks.append(row)
        super().stopTest(test)


def main():
    started = utc()
    run_id = datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
    root = BASE / "artifacts" / run_id
    root.mkdir(parents=True)
    test_adapter.ARTIFACT_ROOT = root
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(test_adapter.AdapterTests)
    with (root / "unittest.log").open("w", encoding="utf-8") as log:
        result = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=EvidenceResult).run(suite)
    files = [BASE / name for name in ("adapter.py", "fixture_support.py", "test_adapter.py", "run_tests.py", "demo.py", "README.md", "fixtures/synthetic_bundle.json")]
    files += sorted(root.rglob("*"))
    hashes = []
    for file in files:
        if file.is_file():
            data = file.read_bytes()
            hashes.append({"path": str(file.relative_to(BASE)).replace("\\", "/"),
                           "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    evidence = {
        "schema": "offline-memory-evidence-v1", "run_id": run_id,
        "scope": "NEW offline adapter with synthetic SQLite stores only; not a Hindsight/Host/worker isolation certification",
        "started_at": started, "finished_at": utc(), "python": platform.python_version(),
        "python_executable": sys.executable, "sqlite": sqlite3.sqlite_version,
        "command": [sys.executable, "-B", "remediation/memory/run_tests.py"],
        "working_directory": str(Path.cwd()), "hash_algorithm": "SHA-256",
        "result": "PASS" if result.wasSuccessful() else "FAIL",
        "tests_run": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
        "skipped": len(result.skipped), "checks": result.checks, "sha256_manifest": hashes,
        "fixes_during_development": [{
            "observed": "First unittest run: 19 passed / 1 ERROR, Windows WinError 32 while injecting missing-ledger fault",
            "cause": "sqlite3.Connection context manager commits/rolls back but does not close; provision retained a connection",
            "fix": "sqlite_store context manager explicitly closes in finally; provision/backup and fault-injection fixtures use it",
            "regression": "test_missing_ledger_after_restore_is_not_empty_ledger + test_even_initially_empty_ledger_missing_is_unavailable"
        }],
        "not_tested": [
            "Production Hindsight recall/reflect/page APIs, native vulnerabilities, plugins and hooks",
            "POSIX fallback file locking; Windows msvcrt file locking is the path exercised here",
            "Real worker identity, OS ACL/process isolation and same-OS-account bypass prevention",
            "Real TLS/provider payloads, network traffic and historical cloud deletion",
            "Host/Task Board integration, boot/power-loss durability, distributed identity",
            "Rollback/rewrite of the ENTIRE trusted policy/key + anchor + ledger together"
        ],
        "review_hardening": [
            "Trusted Adapter.bind creates fixed-identity worker handle; request methods accept no principal/role/permissions and no bind",
            "Independent OS state.lock spans ledger commit/anchor updates; two real Python processes delete different doc IDs, both events survive old-backup recovery",
            "Document body SHA-256 is recomputed each read; derivative cache body tampering rejects read/export before emit"
        ],
        "boundary": "Only trusted bootstrap may retain Adapter/bind/control plane; workers receive fixed-identity session methods. No real identity authentication or reflection/OS sandbox. Synthetic HMAC key is public test material; same-account code can bypass the adapter. No production isolation claim."
    }
    text = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
    (root / "evidence.json").write_text(text, encoding="utf-8")
    (BASE / "evidence.json").write_text(text, encoding="utf-8")
    print(json.dumps({"result": evidence["result"], "tests_run": result.testsRun,
                      "failures": len(result.failures), "errors": len(result.errors),
                      "evidence": str(BASE / "evidence.json"), "run_id": run_id}, ensure_ascii=False))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
