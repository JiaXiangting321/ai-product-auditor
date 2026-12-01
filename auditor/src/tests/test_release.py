from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import subprocess
import sys

from app import ROOT, build
from evaluate_gate import assess
from iteration import iterate
from protocol.artifact_hash import path_digest
from releases import register, activate, current
from vision import write_json, write_rows
from protocol.contracts import read_rows


class ReleaseTest(unittest.TestCase):
    def test_local_gate_blocks_regression_and_binds_hashes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, candidate = root/"base", root/"candidate"
            build(SimpleNamespace(rules=ROOT/"data/rules.jsonl",config=ROOT/"config.luna.json",out=base))
            tasks = read_rows(ROOT/"data/inputs/tasks.jsonl", False)
            tasks = [t for t in tasks if t["rule_id"]=="B001"][:2]
            write_rows(root/"tasks.jsonl", tasks[:1])
            write_json(root/"feedback.json",dict(schema_version="1.3.1",feedback_id="synthetic",
                       base_artifact_sha256=path_digest(base),items=[]))
            iterate(base,root/"feedback.json",root/"tasks.jsonl",candidate)
            record = register(base)
            state = dict(active=record,baseline=record,history=[])
            version = "sha256:"+path_digest(base/"engine")
            for t,group in zip(tasks,["repair","protected"]):
                folder = root/group
                ref = {k:t[k] for k in ("audit_unit_id","rule_id","rule_version")}
                ref.update(label="pass", applicability="not_applicable")
                pred = dict(ref,execution_status="completed",reason="synthetic fixture",reason_code="rule_not_applicable",
                            artifact_version=version,latency_ms=0,cost_units=None,trace_id="fixture",evidence=[])
                for f,row in (("inputs",t),("references",ref),("baseline",pred),("candidate",pred)):
                    write_rows(folder/(f+".jsonl"),[row])
            result = assess(base,candidate,root/"repair",root/"protected")
            self.assertTrue(result["promotion_eligible"])
            write_rows(root/"protected/candidate.jsonl",[])
            bad = assess(base,candidate,root/"repair",root/"protected")
            with self.assertRaises(ValueError):
                activate(state,candidate,bad)
            self.assertEqual(current(state),record)
            activate(state,candidate,result)
            self.assertEqual(current(state)["sha256"],path_digest(candidate))
            state_path = root/"release.json"
            write_json(state_path,state)
            rolled_back = subprocess.check_output([sys.executable,"-B",str(ROOT/"releases.py"),
                                                  "--state",str(state_path),"rollback"],text=True).strip()
            self.assertEqual(Path(rolled_back),base)
            reload_path = subprocess.check_output([sys.executable,"-B",str(ROOT/"releases.py"),
                                                  "--state",str(state_path),"current"],text=True).strip()
            self.assertEqual(path_digest(reload_path),record["sha256"])
