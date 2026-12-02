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

    def test_bom_first_habit_row_and_comment_delimiters(self):
        self.habits.write_text("| 工作 | trigger | old |\n", encoding="utf-8-sig")
        self.assertEqual(self.upsert("trigger", "--rule", "new"), 0)
        before = "| 工作 | trigger | new |\n".encode()
        self.assertEqual(self.habits.read_bytes(), before)
        for marker in ("<!--", "-->"):
            self.assertEqual(self.upsert("trigger", "--rule="+marker), 1)
            self.assertEqual(self.cli("habit", "upsert", "--category", "工作", "--trigger="+marker, "--rule", "valid"), 1)
        self.assertEqual(self.habits.read_bytes(), before)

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
        entry = next(line for line in first.decode().splitlines() if line.startswith("- [example]"))
        index.write_text(entry + "\n", encoding="utf-8-sig")
        self.assertEqual(register("\ufeff" + valid), 0)
        self.assertEqual(index.read_bytes(), (entry + "\n").encode())
        index.write_bytes(first)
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

    def test_bom_config_event_and_runner_result(self):
        from argparse import Namespace
        import contextlib
        from datetime import datetime, timezone
        import io
        import runner
        from accounting import local_day, rows, settings
        from unittest.mock import patch
        config = self.home/"config.json"
        config.write_text(json.dumps(self.cfg), encoding="utf-8-sig")
        self.assertEqual(settings(), (self.home, self.cfg))
        day = local_day(datetime.now(timezone.utc), self.cfg["budget"]["timezone"])
        logs = self.home/"logs"
        logs.mkdir()
        first = {"kind": "host-llm", "costCNY": 1.25}
        (logs/(str(day)+".jsonl")).write_text(json.dumps(first)+"\n", encoding="utf-8-sig")
        raw = b'\xef\xbb\xbf{"type":"result","result":"ok","costCNY":0.5}\n{"type":"end"}\n'
        cmd = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({raw!r})"]
        args = Namespace(workdir=str(self.home), backend="kimi", prompt="test", allow_write=False, timeout=5)
        with patch.object(runner, "cli_command", return_value=cmd), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(runner.run(args), 0)
        result = json.loads(output.getvalue())
        self.assertEqual((result["result_text"], result["costCNY"]), ("ok", 0.5))
        self.assertEqual(next(rows(self.home, day)), first)

    def test_dashboard_metadata_and_privacy(self):
        from accounting import local_day
        from datetime import datetime, timedelta
        now = datetime.fromisoformat("2026-03-09T16:30:00+00:00")
        self.cfg["identity"].update(assistantName="Butler", callUser="never-display-owner")
        self.cfg["guard"]["sensitiveTerms"] = ["sensitive-sample"]
        (self.home/"denylist.txt").write_text("file-denied\n", encoding="utf-8-sig")
        handoff = self.home/"handoff.md"
        original = handoff.read_text(encoding="utf-8")
        handoff.write_text(original.replace("## 活跃任务（≤3）\n", "## 活跃任务（≤3）\n"
            "- SENSITIVE-SAMPLE near Q:\\Private folder\\note.md\n- file-denied and /var/local/hidden.md\n"
            + "x"*100 + "\n- fourth line\n").replace("<!--auto:begin-->", "## Unrelated\nbody-marker\n<!--auto:begin-->"),
            encoding="utf-8")
        (self.home/"habits.md").write_text("| 类别 | 触发条件 | 规则 |\n| --- | --- | --- |\n| a | b | body-marker |\n",
                                           encoding="utf-8-sig")
        (self.home/"playbooks/a.md").write_text("body-marker", encoding="utf-8")
        (self.home/"tombstone-ledger.json").write_text('{"tombstones":[{}]}', encoding="utf-8")
        (self.home/"board-snapshot.json").write_text(json.dumps({"cards": [
            {"id":"TASK-1","title":"file-denied " + "x"*100,"status":"done","tags":["待决策"],"body":"body-marker"},
            {"id":"sensitive-sample","title":r"Notes \\server\hidden.md","status":"running","receipt":"body-marker"}
        ]}), encoding="utf-8")
        logs = self.home/"logs"
        logs.mkdir()
        def append(path, at, **row):
            with path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(dict(at=at.isoformat(), **row)) + "\n")
        for hours, cost in [(0, 2.5), (48, 1.0), (170, 99)]:
            at = now-timedelta(hours=hours)
            day = local_day(at, self.cfg["budget"]["timezone"])
            append(logs/(str(day)+".jsonl"), at, kind="host-llm", costCNY=cost)
        today = local_day(now, self.cfg["budget"]["timezone"])
        append(logs/(str(today)+".jsonl"), now, kind="external-settle", ok=True, backend="kimi",
               run_id="abcdefgh1234", duration_ms=3, exit_code=0, costCNY=0, result_text="body-marker")
        routes = logs/"routing.jsonl"
        append(routes, now, tier="code", tried=[{}, {}], fallbackReason="timeout")
        append(routes, now-timedelta(hours=25), tier="code", tried=[{}])
        output = self.home/"custom"/"data.js"
        self.scan(self.home, self.cfg, now, board_js=output)
        self.assertFalse((self.home/"board-data.js").exists())
        raw = output.read_text(encoding="utf-8")
        self.assertTrue(raw.startswith("window.DSH_BOARD_DATA = ") and raw.endswith(";\n"))
        data = json.loads(raw.removeprefix("window.DSH_BOARD_DATA = ").removesuffix(";\n"))
        serialized = json.dumps(data, ensure_ascii=False).lower()
        for value in ("sensitive-sample", "file-denied", "body-marker", "never-display-owner",
                      "calluser", "private folder", "hidden.md", "fourth line"):
            self.assertNotIn(value, serialized)
        self.assertEqual(data["schemaVersion"], "1.0")
        self.assertEqual(data["hostVersion"], "DSH 0.2.2-rc.1")
        self.assertEqual(data["assistantName"], "Butler")
        sections = data["handoff"]["sections"]
        self.assertEqual(sections["activeTasks"], ["[REDACTED] near <PATH>", "[REDACTED] and <PATH>", "x"*60])
        self.assertEqual(data["board"]["cards"][0]["title"], "[REDACTED] " + "x"*37)
        self.assertEqual(data["board"]["findings"]["done_without_receipt"], ["TASK-1"])
        self.assertEqual(data["handoff"]["auto24h"]["externalRuns"]["recent"][0]["runId"], "abcdefgh")
        self.assertEqual(data["budget"]["costCNY"], 2.5)
        self.assertEqual(len(data["budget"]["trend7d"]), 7)
        self.assertEqual(sum(row["costCNY"] for row in data["budget"]["trend7d"]), 3.5)
        self.assertEqual(data["routing"]["tiers"]["code"], dict(calls=1, fallbacks=1, primary="example-provider/code-model"))
        self.assertEqual(data["defense"]["tombstone"]["count"], 1)
        self.assertEqual(data["defense"]["memory"]["habitsCount"], 1)
        self.assertEqual(data["defense"]["memory"]["playbooksCount"], 1)
        self.assertEqual(data["defense"]["injection"]["totalLimitBytes"], 6144)

    def test_scan_lock_covers_snapshot_reads_and_writes(self):
        from contextlib import contextmanager
        from datetime import datetime, timezone
        from unittest.mock import patch
        scope = self.scan.__globals__
        active = False
        seen = set()

        @contextmanager
        def lock(home):
            nonlocal active
            self.assertEqual(home, self.home)
            self.assertFalse(active)
            active = True
            try:
                yield
            finally:
                active = False

        def checked(key):
            func = scope[key]
            def inside(*args, **kwargs):
                self.assertTrue(active, key)
                seen.add(key)
                return func(*args, **kwargs)
            return inside

        operations = ("rows", "board_summary", "dashboard", "atomic")
        with patch.dict(scope, dict(locked=lock, **{key: checked(key) for key in operations})):
            self.scan(self.home, self.cfg, datetime.now(timezone.utc))
        self.assertEqual(seen, set(operations))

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
