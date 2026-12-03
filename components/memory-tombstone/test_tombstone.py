import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import safe_ingest as gate


class Admission(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, DSH_CHIEF_HOME=tmp.name))
        self.retain = self.enterContext(patch.object(gate, "raw_retain", return_value={"success": True}))
        cfg = {"workspaces":{"roots":{"r":tmp.name}}, "guard":{"sensitiveTerms":["private"], "sensitivePaths":["r:profile"]}}
        (self.home/"config.json").write_text(json.dumps(cfg))

    def test_dual_hash_and_id_across_banks(self):
        gate.register_tombstone("a", "doc", "e\u0301\r\n")
        for doc, text in [("doc","other"), ("new","é\n"), ("other","e\u0301\r\n")]:
            self.assertFalse(gate.safe_ingest("b",doc,text)[0])
        self.retain.assert_not_called()

    def test_corrupt_and_malformed(self):
        for value in [b"{", b"{}", b'{"tombstones":[{}]}']:
            (self.home/"tombstone-ledger.json").write_bytes(value)
            self.assertFalse(gate.safe_ingest("b","id","ok")[0])
        self.retain.assert_not_called()

    def test_source_and_terms(self):
        self.assertFalse(gate.safe_ingest("b","id","ok",source_path=self.home/"profile"/"new")[0])
        self.assertEqual(gate.safe_ingest("b","id","private")[1]["reason"],"sensitive-term-0")
        self.retain.assert_not_called()
        self.assertTrue(gate.safe_ingest("b","id","ok")[0])

    def test_disabled_hindsight_never_sends(self):
        path = self.home/"config.json"
        cfg = json.loads(path.read_bytes())
        cfg["hindsight"] = {"enabled": False}
        path.write_text(json.dumps(cfg))
        self.assertFalse(gate.safe_ingest("b", "id", "ok")[0])
        self.retain.assert_not_called()
