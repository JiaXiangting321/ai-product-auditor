from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import registry
from app import ROOT
from vision import read_json

class RegistryTest(unittest.TestCase):
    def test_fault_isolation_resume_reuse_and_rule_change(self):
        with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            root = Path(tmp)
            source = root/"rules.jsonl"
            rows = [r for r in map(json.loads,(ROOT/"data/competition-rules.jsonl").read_text().splitlines())
                    if r["rule_id"] in ("R049","R050")]
            source.write_text(json.dumps(rows[0])+"\n{}\n"+json.dumps(rows[1])+"\n")
            state = dict(rules={},jobs={},latest_build={},imports=[])
            receipt = registry.import_rules(state,source)
            self.assertEqual(receipt["issues"][0]["line"],2)
            self.assertEqual(receipt["imported"],2)
            keys = sorted(state["rules"])
            config = ROOT/"config.luna.json"
            original = registry.app.build
            def interrupted(args):
                if "R050" in args.rules.read_text():
                    raise KeyboardInterrupt
                original(args)
            with patch.object(registry.app,"build",side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
                registry.build_rules(root,state,keys,config)
            state = read_json(root/"state.json")
            summary = registry.build_rules(root,state,keys,config)
            self.assertEqual(summary,dict(built=1,reused=1,failed=0))
            old = state["latest_build"].copy()
            rows[0]["title"] += "（合成版本变化）"
            source.write_text("\n".join(map(json.dumps,rows)))
            registry.import_rules(state,source)
            summary = registry.build_rules(root,state,keys,config)
            self.assertEqual(summary,dict(built=1,reused=1,failed=0))
            self.assertEqual(state["latest_build"][keys[1]],old[keys[1]])
            self.assertNotEqual(state["latest_build"][keys[0]],old[keys[0]])
