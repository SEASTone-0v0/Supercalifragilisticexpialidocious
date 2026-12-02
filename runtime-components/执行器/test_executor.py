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
