"""离线单测：同 docid/同内容 hash 拒绝，未命中不阻断。不运行 b2_verify（会写 daemon bank）。"""
import os
import tempfile
import unittest
from pathlib import Path

import safe_ingest as si


class TombstoneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_ledger = si.LEDGER
        si.LEDGER = Path(self.tmp.name) / "tombstone-ledger.json"
        self.orig_base = si.BASE
        si.BASE = "http://127.0.0.1:9077"
        self.calls = []

        def fake_raw_retain(bank, document_id, content, timestamp=None, tags=None):
            self.calls.append((bank, document_id, content))
            return {"success": True}

        self.orig_raw_retain = si.raw_retain
        si.raw_retain = fake_raw_retain

    def tearDown(self):
        si.LEDGER = self.orig_ledger
        si.BASE = self.orig_base
        si.raw_retain = self.orig_raw_retain
        self.tmp.cleanup()

    def test_same_docid_rejected(self):
        si.register_tombstone("b", "doc-1", "hello world", reason="test")
        ok, detail = si.safe_ingest("b", "doc-1", "different content")
        self.assertFalse(ok)
        self.assertTrue(detail["rejected"])
        self.assertEqual(self.calls, [], "must not retain on tombstone hit")

    def test_same_content_hash_rejected(self):
        si.register_tombstone("b", "doc-1", "same content")
        ok, detail = si.safe_ingest("b", "doc-2", "same content")
        self.assertFalse(ok)
        self.assertTrue(detail["rejected"])
        self.assertEqual(self.calls, [])

    def test_miss_not_blocked(self):
        ok, detail = si.safe_ingest("b", "doc-3", "brand new")
        self.assertTrue(ok)
        self.assertFalse(detail["rejected"])
        self.assertEqual(len(self.calls), 1)

    def test_base_reads_env(self):
        os.environ["HINDSIGHT_BASE_URL"] = "http://127.0.0.1:9999"
        import importlib
        importlib.reload(si)
        self.assertEqual(si.BASE, "http://127.0.0.1:9999")
        del os.environ["HINDSIGHT_BASE_URL"]


if __name__ == "__main__":
    unittest.main(verbosity=2)
