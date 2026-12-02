import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from verify_release import scan


class Tools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root/"private"
        self.dest = self.root/"plugins"

    def install(self, *args, expected=0):
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("install_local.py")), *args],
                                env=dict(os.environ, DSH_CHIEF_HOME=str(self.home)), capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr)

    def test_install_cycle(self):
        self.install("init", "--dry-run")
        self.assertFalse(self.home.exists())
        self.install("init")
        for mode in ("junction", "copy"):
            self.install("sync", "--dsh-plugins-dir", str(self.dest), "--mode", mode)
            self.install("verify")
            self.assertEqual(len(list(self.dest.iterdir())), 3)
        self.install("uninstall")
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertTrue((self.home/"config.json").exists())

    def test_foreign_directory(self):
        (self.dest/"model-routing").mkdir(parents=True)
        self.install("init")
        self.install("sync", "--dsh-plugins-dir", str(self.dest), expected=1)
        self.assertEqual(len(list(self.dest.iterdir())), 1)

    def test_no_self_exemption_masking(self):
        samples = ["C:"+"/Users/"+"test", "ghp_"+"Z"*30, "-----BEGIN "+"PRIVATE KEY-----",
                   "139"+"87654321", "someone"+"@"+"invalid.test", "Ｑ"+"PRIVATE"]
        for sample in samples:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertTrue(scan("tools/verify_release.py", sample.encode(), ["qprivate"]))
            self.assertNotIn(sample, output.getvalue())
            self.assertEqual(len(output.getvalue().strip().split(":", 3)), 4)
        with contextlib.redirect_stdout(io.StringIO()):
            for name in ["config.json", "local/test"]:
                self.assertTrue(scan(name, b"", []))

    def test_index_and_history(self):
        env = dict(os.environ, DSH_RELEASE_DENYLIST=str(self.root/"terms"),
                   GIT_AUTHOR_NAME="Example", GIT_COMMITTER_NAME="Example",
                   GIT_AUTHOR_EMAIL="test@example.org", GIT_COMMITTER_EMAIL="test@example.org")
        (self.root/"terms").write_text("Ｑ"+"PRIVATE", encoding="utf-8")
        repo = self.root/"repo"
        repo.mkdir()
        def cmd(*args):
            return subprocess.run(args, cwd=repo, env=env, capture_output=True).returncode
        check = [sys.executable, "-B", str(Path(__file__).with_name("verify_release.py"))]
        self.assertEqual(cmd("git", "init", "-q"), 0)
        file = repo/"a"
        file.write_text("Q"+"PRIVATE")
        self.assertEqual(cmd("git", "add", "a"), 0)
        file.write_text("clean")
        self.assertEqual(cmd(*check, "--staged"), 1)
        self.assertEqual(cmd(*check, "--check"), 0)
        self.assertEqual(cmd("git", "commit", "-qm", "first"), 0)
        self.assertEqual(cmd("git", "commit", "-qam", "second"), 0)
        self.assertEqual(cmd(*check, "--history"), 1)

    def test_invalid_guard_configuration_cannot_replace_installed_bundles(self):
        import json
        self.install("init")
        self.install("sync", "--dsh-plugins-dir", str(self.dest), "--mode", "copy")
        before = (self.home/"installation.json").read_bytes()
        path = self.home/"config.json"
        cfg = json.loads(path.read_bytes())
        cfg["guard"]["crossWorkspaceWrite"] = "permissive"
        path.write_text(json.dumps(cfg))
        self.install("sync", expected=1)
        self.assertEqual(before, (self.home/"installation.json").read_bytes())
