import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import Auditor, ROOT, build
from evaluation_plugins import conclusion, evidence, execute
from iteration import iterate
from protocol.artifact_hash import path_digest
from vision import read_json, write_json, write_rows


class CompetitionTest(unittest.TestCase):
    def test_full_build_review_and_bound_candidate(self):
        with TemporaryDirectory() as tmp:
            run = Path(tmp)
            base = run / "build"
            build(SimpleNamespace(config=ROOT/"config.luna.json", rules=ROOT/"data/competition-rules.jsonl", out=base))
            auditor = Auditor(base, None)
            self.assertEqual(len(auditor.policy["rules"]), 62)
            task = json.loads((ROOT/"data/inputs/tasks.jsonl").read_text().splitlines()[0])
            task["rule_id"] = "R060"
            task["rule_version"] = "3.0"
            material = next(item for item in task["materials"] if item["role"] == "package_photos")
            result = dict(label="ambiguous", model_pages=[dict(material_id=material["material_id"],
                          page_index=material["page_index"], package={"status": "missing"},
                          tag={"status": "readable", "field_name": "型号", "value": "SYN-1"})])
            with patch.object(auditor.vision, "complete", return_value=json.dumps(result)) as call:
                pred, _, _, _ = auditor.audit(task, ROOT/"data/inputs")
                self.assertEqual(pred["execution_status"], "completed")
                self.assertIn("未定义", call.call_args.args[0][0]["text"])
            write_rows(run/"task.jsonl", [task])
            packet = dict(schema_version="1.3.1", feedback_id="test", base_artifact_sha256=path_digest(base),
                          items=[dict(packet_id="p", audit_unit_id=task["audit_unit_id"],
                                      teacher_source="fixture", teacher_proposal="按80毫米判定")])
            write_json(run/"feedback.json", packet)
            iterate(base, run/"feedback.json", run/"task.jsonl", run/"candidate")
            receipt = read_json(run/"candidate/iteration_report.json")
            self.assertEqual(receipt["decisions"][0]["decision"], "defer")
            self.assertEqual(path_digest(base), packet["base_artifact_sha256"])
            self.assertEqual(Auditor(run/"candidate", None).version, auditor.version)
            with self.assertRaises(ValueError):
                iterate(base, run/"feedback.json", run/"task.jsonl", run/"candidate")

    def test_plugin_isolation_and_empty(self):
        payload = dict(inputs=[], outputs=[], references=[], context={})
        self.assertIsNone(conclusion(**payload)["metrics"]["accuracy"])
        self.assertFalse(evidence(**payload)["errors"])
        self.assertEqual(execute("absent", payload, 10)["errors"][0]["code"], "plugin_failed")
        self.assertEqual(execute("conclusion", payload, 0.0001)["errors"][0]["code"], "plugin_timeout")
        self.assertFalse(execute("conclusion", payload, 10)["errors"])
