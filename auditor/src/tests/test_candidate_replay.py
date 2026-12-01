import unittest

from app import ROOT
from evaluate_run import decisive_evidence_checks, read_rows
from app import Auditor
from protocol.contracts import bbox_ok


class CandidateReplayTest(unittest.TestCase):
    def test_public_arrow_lists_and_occlusion_evidence(self):
        out=ROOT.parent/"demo/result"
        Auditor(ROOT.parent/"build",None)
        if not out.exists():
            self.fail("Generate the portable demo outputs before running the release suite")
        rows = read_rows(out / "predictions.jsonl", False)
        traces = read_rows(out / "predictions.jsonl.trace.jsonl", False)
        self.assertTrue(all(row["execution_status"] == "completed" for row in rows))

        cases = {
            "uac91": ("pass", "pairs_match", ("a × 型号 EDU-753", "b × 型号 EDU-268")),
            "u6e21": ("reject", "unexpected_component_pair", ("a × 型号 EDU-268", "b × 型号 EDU-753")),
            "u68ba": ("reject", "component_pair_missing", ("完整组件列表的检查范围",)),
            "u46f4": ("ambiguous", "component_pair_unreadable", ("b × 型号 不可读",)),
        }
        for prefix, (label, code, facts) in cases.items():
            with self.subTest(prefix=prefix):
                row, = [row for row in rows if row["audit_unit_id"].startswith(prefix)]
                self.assertEqual((row["label"], row["reason_code"]), (label, code))
                trace, = [trace for trace in traces if trace["trace_id"] == row["trace_id"]]
                evidence = [item for finding in trace["findings"] if finding["code"] == code
                            for item in finding["evidence"]]
                self.assertTrue(all(any(fact in item["fact"] and item["page_index"] == 1
                                        and item.get("bbox") for item in evidence) for fact in facts))

        matrix, = [row for row in rows if row["audit_unit_id"].startswith("uf5ae")]
        self.assertEqual(matrix["label"], "reject")
        self.assertTrue(any(item["fact"] == "组件 T3 × 型号 P253，不可读" for item in matrix["evidence"]))
        self.assertFalse(any(item["fact"] == "组件 T3 × 型号 P253，无记录" for item in matrix["evidence"]))
        masked, = [row for row in read_rows(out/"annotations.jsonl",False)
                   if row["annotation_id"]=="public-annotation-2"]
        self.assertIsNone(masked["value"])
        self.assertEqual(masked["status"], "unreadable")
        self.assertTrue(bbox_ok(masked["bbox"]))

    def test_decisive_evidence_is_reported_separately_and_bound_to_trace(self):
        ref = {"audit_unit_id": "case", "rule_id": "R050", "rule_version": "3.0", "label": "reject"}
        row = ref | {"execution_status": "completed", "trace_id": "trace"}
        arguments = ([ref], {"case": row}, {"case": "reject"})
        self.assertEqual(decisive_evidence_checks(*arguments, [])["pending_ids"], ["case"])
        review = {"audit_unit_id": "case", "trace_id": "trace", "status": "incorrect",
                  "reason": "The decisive finding cited an unrelated source region."}
        result = decisive_evidence_checks(*arguments, [review])
        self.assertEqual(result["label_correct_decisive_evidence_incorrect"][0]["audit_unit_id"], "case")
        with self.assertRaises(ValueError):
            decisive_evidence_checks(*arguments, [review | {"trace_id": "old"}])
