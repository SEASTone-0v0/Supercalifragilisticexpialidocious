"""verify_release.py 离线自回归单测（stdlib only）。

覆盖：每个私有串、session UUID、真实 Host run-id（阳性/阴性）、token、私钥；
违禁物（runs/test-runs/artifacts/backups/tmp、.bak 任意位置、二进制后缀）；
markdown 断链与合法相对链接、代码块不误判；--check 回读比对（生成→通过，篡改→失败）。
全部使用临时目录，不污染仓库。
"""
import contextlib
import hashlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_release as vr  # noqa: E402


class VerifyReleaseTest(unittest.TestCase):
    def test_each_private_string_caught(self):
        for s in vr.PRIVATE_STRINGS:
            errs = vr.check_text(Path("x.md"), f"prefix {s} suffix")
            self.assertTrue(any("private string" in e for e in errs), f"{s!r} not caught")

    def test_session_uuid_caught(self):
        errs = vr.check_text(Path("x.md"), "session-12345678-1234-1234-1234-123456789abc")
        self.assertTrue(any("session" in e for e in errs))

    def test_run_id_caught_and_negative(self):
        pos = vr.check_text(Path("x.md"), "run-20991231T235959Z-deadbeef")
        self.assertTrue(any("run-id" in e for e in pos))
        neg = vr.check_text(Path("x.md"), "run-123-not-a-run-id")
        self.assertFalse(any("run-id" in e for e in neg))

    def test_token_caught(self):
        for tok in ("ghp_" + "a" * 24, "sk-" + "b" * 24):
            errs = vr.check_text(Path("x.md"), tok)
            self.assertTrue(any("token" in e for e in errs), tok)

    def test_private_key_caught(self):
        errs = vr.check_text(Path("x.md"), "-----BEGIN RSA PRIVATE KEY-----")
        self.assertTrue(any("private key" in e for e in errs))

    def test_is_bad_forbidden(self):
        for p in ("runs/x.jsonl", "a/test-runs/b", "artifacts/x", "backups/x.md",
                  "tmp-1/x", "node_modules/x", "__pycache__/x", "x.pyc", "x.sqlite3",
                  "x.jsonl", "x.zstd", "x.log", "x.exe", "x.dll", ".git/config",
                  "lib/index.js.bak-20261120", "x.bak", "x.bak.md"):
            self.assertTrue(vr.is_bad(Path(p)), p)

    def test_is_bad_legal(self):
        for p in ("docs/readme.md", "lib/tiers.js", "components/model-routing/test.mjs",
                  "apps/weekly-planner/index.html"):
            self.assertFalse(vr.is_bad(Path(p)), p)

    def test_check_links(self):
        tmp = tempfile.mkdtemp()
        old_root = vr.ROOT
        try:
            vr.ROOT = Path(tmp)
            (Path(tmp) / "docs").mkdir()
            (Path(tmp) / "docs" / "real.md").write_text("x", encoding="utf-8")
            doc = Path(tmp) / "docs" / "x.md"
            self.assertEqual(vr.check_links(doc, "[ok](real.md)"), [])
            self.assertTrue(any("broken" in e for e in vr.check_links(doc, "[bad](missing.md)")))
            self.assertEqual(vr.check_links(doc, "[ext](https://x.dev/a) [m](mailto:a@b.c)"), [])
            self.assertEqual(vr.check_links(doc, "```\n[not](missing.md)\n```"), [])
        finally:
            vr.ROOT = old_root
            shutil.rmtree(tmp, ignore_errors=True)

    def test_walk_ignores_git_metadata(self):
        tmp = tempfile.mkdtemp()
        old_root = vr.ROOT
        try:
            vr.ROOT = Path(tmp)
            (Path(tmp) / ".git" / "objects").mkdir(parents=True)
            (Path(tmp) / ".git" / "config").write_text("private", encoding="utf-8")
            (Path(tmp) / "README.md").write_text("release", encoding="utf-8")
            self.assertEqual(list(vr.walk()), [Path("README.md")])
            self.assertTrue(vr.is_bad(Path(".git/config")))
        finally:
            vr.ROOT = old_root
            shutil.rmtree(tmp, ignore_errors=True)

    def test_check_mode_roundtrip(self):
        tmp = tempfile.mkdtemp()
        old_root = vr.ROOT
        try:
            vr.ROOT = Path(tmp)
            (Path(tmp) / "a.md").write_text("hello", encoding="utf-8")
            h = hashlib.sha256(b"hello").hexdigest()
            (Path(tmp) / "manifest.sha256").write_text(f"{h}  a.md\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                vr.check_mode()  # OK，不抛异常
            (Path(tmp) / "a.md").write_text("tamper", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    vr.check_mode()
        finally:
            vr.ROOT = old_root
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
