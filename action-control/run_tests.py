"""Run unittest and publish honest, timestamped module-only evidence (stdlib)."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import platform
import sys
import time
import unittest

from controller import fingerprint, load_policy

ROOT = Path(__file__).resolve().parent


def stamp():
    return datetime.now(timezone.utc).isoformat()


class EvidenceResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records = []
        self.current = None

    def startTest(self, test):
        self.current = {"test": test.id(), "started_at_utc": stamp(),
                        "status": "RUNNING"}
        self.started = time.monotonic()
        super().startTest(test)

    def addSuccess(self, test):
        self.current["status"] = "PASS"
        super().addSuccess(test)

    def addFailure(self, test, err):
        self.current.update(status="FAIL", detail=self._exc_info_to_string(err, test))
        super().addFailure(test, err)

    def addError(self, test, err):
        self.current.update(status="ERROR", detail=self._exc_info_to_string(err, test))
        super().addError(test, err)

    def addSkip(self, test, reason):
        self.current.update(status="NOT_TESTED", detail=reason)
        super().addSkip(test, reason)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.current.update(status="FAIL", detail=self._exc_info_to_string(err, test))
        super().addSubTest(test, subtest, err)

    def stopTest(self, test):
        self.current.update(finished_at_utc=stamp(), duration_seconds=round(time.monotonic() - self.started, 6),
                            observations=getattr(test, "evidence", {}))
        self.records.append(self.current)
        super().stopTest(test)


def main():
    started = stamp()
    suite = unittest.defaultTestLoader.discover(str(ROOT), pattern="test_control.py")
    result = unittest.TextTestRunner(verbosity=2, resultclass=EvidenceResult).run(suite)
    sources = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
               for p in sorted(ROOT.glob("*.py"))}
    sources["policy.json"] = hashlib.sha256((ROOT / "policy.json").read_bytes()).hexdigest()
    readme = ROOT / "README.md"
    if readme.exists():
        sources[readme.name] = hashlib.sha256(readme.read_bytes()).hexdigest()
    payload = {
        "schema_version": 1, "scope": "offline subordinate controller module only; not Host T01-T15",
        "started_at_utc": started, "finished_at_utc": stamp(),
        "finished_at_asia_shanghai": datetime.now(timezone(timedelta(hours=8))).isoformat(),
        "python": sys.version, "platform": platform.platform(),
        "policy_version_sha256": fingerprint(load_policy(ROOT / "policy.json")),
        "source_sha256": sources,
        "command": '"' + sys.executable + '" -B remediation/control/run_tests.py',
        "tests_run": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
        "skipped": len(result.skipped), "successful": result.wasSuccessful(),
        "results": result.records,
        "not_tested_gates": [
            "Host Task Board revision/CAS/state transitions, scheduler and actual goal/human authorization",
            "Host T01-T15 end-to-end acceptance, Host/daemon/service restart or kill",
            "OS identity/filesystem/network isolation; direct same-user database/sink bypass",
            "Real external account fencing, irreversible effects and remote receipt finality",
            "Authentication/secret handling, production adapter integration, cross-machine locks",
            "P2 ten samples, P4 hooks/restore/privacy and P0 online/offline/sleep/logout boundaries",
        ],
    }
    output = ROOT / "evidence.json"
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Evidence:", output)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
