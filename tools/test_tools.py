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
        return result.stdout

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

    def test_doctor_readonly_health_and_contention(self):
        self.install("doctor", expected=1)
        self.assertFalse(self.home.exists())
        self.install("init")
        self.install("sync", "--dsh-plugins-dir", str(self.dest))
        self.install("doctor", expected=1)
        snapshot = self.home/"board-snapshot.json"
        snapshot.write_text('{"tasks":[]}')
        self.morning()
        self.assertTrue(json.loads(self.install("doctor"))["ok"])
        lock_file = self.home/".chief.lock"
        inode = lock_file.stat().st_ino
        with locked(self.home):
            self.assertFalse(json.loads(self.install("doctor", expected=1))["ok"])
        self.assertEqual(lock_file.stat().st_ino, inode)
        (self.home/"config.json").write_text('{"identity":false}')
        self.install("doctor", expected=1)
        lock_file.unlink()
        self.install("doctor", expected=1)
        self.assertFalse(lock_file.exists())

    def morning(self):
        script = Path(__file__).resolve().parents[1]/"runtime-components/执行器/morning-scan.py"
        subprocess.run([sys.executable, "-B", str(script)], check=True, capture_output=True,
                       env=dict(os.environ, DSH_CHIEF_HOME=str(self.home)))
        return json.loads((self.home/"board-data.js").read_text().split(" = ", 1)[1][:-2])

    def test_plugin_preimage_to_dashboard_id_and_safe_restore(self):
        import shutil
        from datetime import datetime
        from hashlib import sha256
        self.install("init")
        work = self.root/"work"
        work.mkdir()
        cfg_file = self.home/"config.json"
        cfg = json.loads(cfg_file.read_bytes())
        cfg["workspaces"]["roots"] = {"chief": str(work)}
        cfg_file.write_text(json.dumps(cfg))
        target = work/("资料"*35 + ".txt")
        target.write_bytes(b"original")
        root = Path(__file__).resolve().parents[1]
        script = """import {backupWriter} from './runtime-components/dsh-global-watch/backup.js';
import {canonical} from './runtime-components/dsh-global-watch/guards.js';
backupWriter(process.argv[1])(canonical(process.argv[2]),{dedupMin:0,maxMB:1,ttlDays:14},'UTC');"""
        subprocess.run([shutil.which("node") or "node", "--input-type=module", "-e", script,
                        str(self.home), str(target)], cwd=root, check=True)
        row, = self.morning()["defense"]["backup"]["recentSnapshots"]
        listed, = json.loads(self.install("backups"))
        self.assertEqual(row["fileName"], target.name)
        self.assertEqual(row["sizeBytes"], 8)
        self.assertIsNotNone(datetime.fromisoformat(row["savedAt"]).tzinfo)
        self.assertRegex(row["id"], r"^[a-zA-Z0-9._-]{1,64}$")
        self.assertEqual(listed, dict(row, checksum="ok"))
        checksum, = (self.home/"backups").rglob("*.sha256")
        payload = checksum.with_suffix("")
        target.write_bytes(b"modified")
        self.install("restore", row["id"], "--dry-run")
        self.assertEqual(target.read_bytes(), b"modified")
        self.assertEqual(len(json.loads(self.install("backups"))), 1)
        checksum.write_text("0"*64)
        self.install("restore", row["id"], expected=1)
        self.assertEqual(target.read_bytes(), b"modified")
        checksum.write_text(sha256(b"original").hexdigest())
        self.install("restore", row["id"], "--target", str(self.root/"outside"), expected=1)
        self.install("restore", row["id"])
        self.assertEqual(target.read_bytes(), b"original")
        history = json.loads(self.install("backups"))
        self.assertEqual(len(history), 2)
        self.assertNotEqual(history[0]["id"], history[1]["id"])
        self.assertEqual(self.morning()["defense"]["backup"]["usedBytes"], 16)
        Path(str(payload)+".path").unlink()
        legacy = str(payload.relative_to(self.home/"backups"))
        self.install("restore", legacy, expected=1)
        self.install("restore", legacy, "--target", str(work/"copy"))
        self.assertEqual((work/"copy").read_bytes(), b"original")

    def test_release_uses_chief_home_then_explicit_override(self):
        repo = self.root/"repo"
        repo.mkdir()
        self.home.mkdir()
        subprocess.run(["git","init","-q"], cwd=repo, check=True)
        (repo/"note").write_text("private-fixture")
        (self.home/"denylist.txt").write_text("private-fixture")
        env = dict(os.environ, DSH_CHIEF_HOME=str(self.home))
        env.pop("DSH_RELEASE_DENYLIST", None)
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("verify_release.py")), "--check"]
        self.assertEqual(subprocess.run(cmd, cwd=repo, env=env, capture_output=True).returncode, 1)
        override = self.root/"terms"
        override.write_text("another-fixture")
        env["DSH_RELEASE_DENYLIST"] = str(override)
        self.assertEqual(subprocess.run(cmd, cwd=repo, env=env, capture_output=True).returncode, 0)

    def test_failed_replace_keeps_selected_snapshot_at_quota(self):
        from hashlib import sha256
        from unittest.mock import patch
        from shadow_backups import restore
        self.install("init")
        folder = self.home/"backups"/"20000101"
        folder.mkdir(parents=True)
        snap = folder/"123456abcdef__item.120000"
        snap.write_bytes(b"prior")
        Path(str(snap)+".sha256").write_text(sha256(b"prior").hexdigest())
        target = self.home/"item"
        target.write_bytes(b"x"*1048576)
        cfg = json.loads((self.home/"config.json").read_bytes())
        cfg["guard"]["backup"]["maxMB"] = 1
        from local_io import atomic
        def replace(path, data):
            if path == target:
                raise PermissionError("target in use")
            atomic(path, data)
        with patch("shadow_backups.atomic", replace), self.assertRaises(PermissionError):
            restore(self.home, cfg, "20000101-120000-123456abcdef", target, False)
        self.assertEqual(snap.read_bytes(), b"prior")
        self.assertEqual(target.stat().st_size, 1048576)

    def test_list_masks_names_flagged_by_local_privacy_terms(self):
        self.install("init")
        cfg_file = self.home/"config.json"
        cfg = json.loads(cfg_file.read_bytes())
        cfg["guard"]["sensitiveTerms"] = ["private"]
        cfg_file.write_text(json.dumps(cfg))
        (self.home/"denylist.txt").write_text("hidden")
        folder = self.home/"backups"/"20000101"
        folder.mkdir(parents=True)
        (folder/"123456abcdef__PRIVATE-hidden.txt.120000").write_bytes(b"x")
        raw = self.install("backups")
        row, = json.loads(raw)
        self.assertEqual(row["fileName"], "[REDACTED]-[REDACTED].txt")

    def test_morning_lists_only_latest_five_payloads(self):
        self.install("init")
        folder = self.home/"backups"/"20000101"
        folder.mkdir(parents=True)
        for i in range(7):
            file = folder/f"abcdef012345__example.txt.120000.{i+1}"
            file.write_bytes(b"x")
            os.utime(file, (i+1, i+1))
            Path(str(file)+".path").write_text(str(self.home/"example.txt"), encoding="utf8")
        backup = self.morning()["defense"]["backup"]
        self.assertEqual(backup["usedBytes"], 7)
        self.assertEqual([row["id"] for row in backup["recentSnapshots"]],
                         [f"20000101-120000-{i}-abcdef012345" for i in range(7, 2, -1)])
