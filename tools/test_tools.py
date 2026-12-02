import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from verify_release import scan
from local_io import locked


class Tools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root/"private"
        self.dest = self.root/"plugins"

    def install(self, *args, expected=0):
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("install_local.py")), "--no-dsh-cli", *args],
                                env=dict(os.environ, DSH_CHIEF_HOME=str(self.home)), capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr)

    def test_install_cycle(self):
        self.install("init", "--dry-run")
        self.assertFalse(self.home.exists())
        self.install("init")
        dashboard = self.home/"管家看板.html"
        canonical = Path(__file__).resolve().parents[1]/dashboard.name
        self.assertEqual(dashboard.read_bytes(), canonical.read_bytes())
        dashboard.unlink()
        for mode in ("junction", "copy"):
            self.install("sync", "--dsh-plugins-dir", str(self.dest), "--mode", mode)
            self.install("verify")
            self.assertEqual(len(list(self.dest.iterdir())), 3)
            self.assertEqual(dashboard.read_bytes(), canonical.read_bytes())
        dashboard.write_bytes(b"local")
        self.install("init")
        self.install("sync")
        self.assertEqual(dashboard.read_bytes(), b"local")
        self.assertFalse((self.home/"board-data.js").exists())
        self.install("uninstall")
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertTrue((self.home/"config.json").exists())

    def test_contended_lock_times_out_and_can_be_acquired_again(self):
        from time import monotonic
        with locked(self.home):
            started = monotonic()
            with self.assertRaisesRegex(TimeoutError, r"Failed to acquire lock within 0\.1s: \.chief\.lock"):
                with locked(self.home, timeout=0.1):
                    self.fail("acquired a held lock")
            self.assertGreaterEqual(monotonic() - started, 0.1)
        with locked(self.home, timeout=0):
            pass

    def test_link_registration_and_retry(self):
        from argparse import Namespace
        from unittest.mock import call, patch
        from install_local import run, PLUGINS
        self.install("init")
        dest = self.root/"managed packages"
        args = Namespace(command="sync", dry_run=False, mode="copy", dsh_plugins_dir=dest,
                         dsh_bin="test-cli", no_dsh_cli=False, profile="fixture")
        for src in PLUGINS:
            bundle = Path(__file__).resolve().parents[1]/src
            package = json.loads((bundle/"package.json").read_bytes())
            patch_text = (bundle/package["dsh"]["bundle"]["patch"]).read_text(encoding="utf-8")
            self.assertIn("name: '" + package["name"] + "'", patch_text)
        links = ["link:" + str(dest/Path(src).name) for src in PLUGINS]
        output = io.StringIO()
        with patch.dict(os.environ, DSH_CHIEF_HOME=str(self.home)), contextlib.redirect_stdout(output):
            with patch("install_local.subprocess.run", side_effect=[None, subprocess.CalledProcessError(1,"test-cli")]):
                with self.assertRaises(subprocess.CalledProcessError):
                    run(args)
            with patch("install_local.subprocess.run") as cli:
                run(args)
                self.assertEqual(cli.call_args_list, [
                    call(["test-cli","plugin","--profile","fixture","add",link],check=True) for link in links])
            args.dsh_bin = args.profile = None
            with patch("install_local.shutil.which",return_value="path-cli"), patch("install_local.subprocess.run") as cli:
                run(args)
                self.assertEqual(cli.call_args_list, [call(["path-cli","plugin","add",link],check=True) for link in links])
        for link in links:
            self.assertIn('dsh plugin --profile "fixture" add "' + link + '"', output.getvalue())
            self.assertIn('dsh plugin add "' + link + '"', output.getvalue())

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
        self.install("init")
        self.install("sync", "--dsh-plugins-dir", str(self.dest), "--mode", "copy")
        before = (self.home/"installation.json").read_bytes()
        path = self.home/"config.json"
        cfg = json.loads(path.read_bytes())
        cfg["guard"]["crossWorkspaceWrite"] = "permissive"
        path.write_text(json.dumps(cfg))
        self.install("sync", expected=1)
        self.assertEqual(before, (self.home/"installation.json").read_bytes())
