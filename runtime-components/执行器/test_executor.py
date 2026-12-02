import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


class Learning(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(os.environ, DSH_CHIEF_HOME=str(self.home))
        subprocess.run([sys.executable, "-B", str(ROOT/"tools/install_local.py"), "init"],
                       env=self.env, check=True)
        self.habits = self.home/"habits.md"

    def cli(self, *args):
        return subprocess.run([sys.executable, "-B", str(HERE/"chief_learn.py"), *args],
                              env=self.env, capture_output=True).returncode

    def upsert(self, trigger, *args):
        return self.cli("habit", "upsert", "--category", "工作", "--trigger", trigger, *args)

    def test_habit_overwrite_delete_sensitive(self):
        self.assertEqual(self.upsert("Ａ", "--rule", "one"), 0)
        self.assertEqual(self.upsert("a", "--rule", "two"), 0)
        self.assertNotIn("one", self.habits.read_text(encoding="utf-8"))
        self.assertEqual(self.upsert("b", "--replace", "a", "--rule", "ok"), 0)
        p = self.home/"config.json"
        cfg = json.loads(p.read_bytes())
        cfg["guard"]["sensitiveTerms"] = ["sensitive-sample"]
        p.write_text(json.dumps(cfg), encoding="utf-8")
        before = self.habits.read_bytes()
        for rule in ("SENSITIVE-SAMPLE", "a\nb", "|"):
            self.assertEqual(self.upsert("b", "--rule", rule), 1)
        self.assertEqual(before, self.habits.read_bytes())
        self.assertEqual(self.upsert("b", "--delete"), 0)
        self.assertNotIn(b"ok", self.habits.read_bytes())

    def test_concurrent_capacity(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda n: self.upsert(str(n), "--rule", "x"), range(25)))
        self.assertEqual(results, [0]*25)
        self.assertEqual(self.upsert("new", "--rule", "x"), 3)
        self.assertEqual(self.upsert("0", "--rule", "x"*2304), 3)
        self.assertEqual(self.upsert("0", "--rule", "changed"), 0)

    def test_playbook_registration(self):
        path = self.home/"draft.md"
        example = (self.home/"playbook.md").read_text(encoding="utf-8")
        valid = example.replace("YYYY-MM-DD", "2026-01-01")
        valid = "\n".join(s+"\nExample" if s.startswith("## ") else s for s in valid.splitlines())
        def register(text):
            path.write_text(text, encoding="utf-8")
            return self.cli("playbook", "register", str(path))
        index = self.home/"playbooks/INDEX.md"
        for bad in (example, valid.replace("id: example","id: ../x"), valid.replace("## 结果","## 其他"),
                    valid+"\nx"*61, valid.replace("tier: code", "tier: unknown")):
            self.assertEqual(register(bad), 1)
        self.assertEqual(register(valid), 0)
        first = index.read_bytes()
        self.assertEqual(register(valid), 0)
        self.assertEqual(index.read_bytes(), first)
        self.assertEqual((index.parent/"example.md").read_text(encoding="utf-8"), valid)
        with index.open("a", encoding="utf-8") as f:
            for i in range(19):
                f.write(f"- [x{i}](x{i}.md) example\n")
        self.assertEqual(register(valid.replace("id: example", "id: another")), 3)
        self.assertFalse((index.parent/"another.md").exists())

class Reconciliation(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        import runpy
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        self.enterContext(patch.dict(os.environ, DSH_CHIEF_HOME=tmp.name))
        subprocess.run([sys.executable,"-B",str(ROOT/"tools/install_local.py"),"init"],check=True)
        self.cfg=json.loads((self.home/"config.json").read_bytes())
        self.scan=runpy.run_path(str(HERE/"morning-scan.py"))["reconcile"]

    def test_board_and_rolling_window_preserve_manual_bytes(self):
        from accounting import local_day
        from datetime import datetime, timezone, timedelta
        now=datetime.fromisoformat("2026-03-09T16:30:00+00:00")
        self.assertEqual(str(local_day(now,"Asia/Shanghai")),"2026-03-10")
        self.assertEqual(str(local_day(now,"America/New_York")),"2026-03-09")
        file=self.home/"handoff.md"
        manual="\ufeff决策  \r\n<!--auto:begin-->\r\nold\r\n<!--auto:end-->\r\n 保留  ".encode()
        file.write_bytes(manual)
        logs=self.home/"logs"
        logs.mkdir()
        for h,kind,extra in [(25,"external-settle",{}),(23,"external-settle",{"run_id":"one","exit_code":0,"ok":True,"timed_out":False}),
                             (1,"guard-deny",{"reason":"circuit-open"}),(0,"host-llm-unpriced",{})]:
            at=now-timedelta(hours=h)
            with (logs/(str(local_day(at,"Asia/Shanghai"))+".jsonl")).open("a") as f:
                f.write(json.dumps(dict(kind=kind,at=at.isoformat(),**extra))+"\n")
        board=self.home/"board-snapshot.json"
        board.write_text(json.dumps({"cards":[{"id":1,"status":"done","tags":["待决策","返工"]},
                         {"id":2,"status":"done","parentId":1},{"id":3,"status":"running","updatedAt":"2025-01-01T00:00:00Z"}]}))
        report=self.scan(self.home,self.cfg,now)
        self.assertEqual(report["board"],dict(done_without_receipt=[1],tag_conflict=[1],stale_running=[3]))
        self.assertEqual((report["guard_denials"],report["circuit_opens"],report["unpriced"]),(1,1,2))
        self.assertEqual([x["run_id"] for x in report["runs"]],["one"])
        self.assertEqual((self.home/"handoff.md.prev").read_bytes(),manual)
        self.assertTrue(file.read_bytes().startswith(manual.split(b"old")[0]))
        self.assertTrue(file.read_bytes().endswith(manual.split(b"old")[1]))
        board.unlink()
        self.assertEqual(self.scan(self.home,self.cfg,now)["board"],"unknown")

    def test_backup_removed_during_scan(self):
        from datetime import datetime, timezone
        from unittest.mock import patch
        backups=self.home/"backups"
        backups.mkdir()
        vanished=backups/"gone"
        kept=backups/"kept"
        kept.write_bytes(b"abc")
        # The directory snapshot still identifies the removed entry as a file.
        with patch.object(Path,"rglob",return_value=iter([vanished,kept])), patch.object(Path,"is_file",return_value=True):
            self.assertEqual(self.scan(self.home,self.cfg,datetime.now(timezone.utc))["backup_bytes"],3)

    def test_runner_success_timeout_and_report(self):
        from argparse import Namespace
        import contextlib,io,runner,runpy
        from unittest.mock import patch
        args=Namespace(workdir=str(self.home),backend="kimi",prompt="private-input",allow_write=False,timeout=5)
        for cmd,timeout,expected in [("print('private-output')",5,0),("import time; time.sleep(20)",1,1)]:
            args.timeout=timeout
            with patch.object(runner,"cli_command",return_value=[sys.executable,"-c",cmd]),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(runner.run(args),expected)
        log=next((self.home/"logs").glob("*.jsonl")).read_text()
        self.assertNotIn("private",log)
        last=json.loads(log.splitlines()[-1])
        self.assertTrue(last["timed_out"])
        self.assertFalse(last["ok"])
        summary=runpy.run_path(str(HERE/"budget-report.py"))["main"]()
        self.assertEqual((summary["calls"],summary["unpriced"]),(2,2))
