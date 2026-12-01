"""Protect source-page selection and unverified date localization in RC1."""
import json
import unittest
from unittest.mock import patch

from advanced import result_from_response
from app import Auditor, ROOT, load_tasks
from review_identifier_boxes import reconcile
from vision import read_json

PACKAGE=ROOT.parent


class CertificateEvidenceTest(unittest.TestCase):
    def test_printed_first_page_owns_missing_number_evidence(self):
        tasks=load_tasks(PACKAGE/"demo/inputs/tasks.jsonl")
        raw=read_json(PACKAGE/"demo/replay.json")["advanced"]
        policy=Auditor(PACKAGE/"build",None).policy["rules"]
        task,= [row for row in tasks.values() if row["rule_id"]=="R043"]
        original=json.loads(raw[task["audit_unit_id"]]["response"])
        first=next(page for page in original["certificate_facts"] if page["first_page"]=="yes")
        trace={"rule_id":"R043"}
        one=result_from_response(original,task,policy["R043@3.0"],trace)
        two=result_from_response(original,dict(task,materials=list(reversed(task["materials"]))),policy["R043@3.0"],{})
        self.assertEqual(one,two)
        self.assertEqual(one["label"],"reject")
        proof,=one["evidence"]
        self.assertEqual(proof["material_id"],first["material_id"])
        self.assertNotIn("bbox",proof)
        self.assertEqual(trace["certificate_check"]["localization"][0]["model_bbox"],first["fields"]["home_number"]["bbox"])

    def test_unverified_date_degrades_to_source_page_without_changing_fact(self):
        tasks=load_tasks(PACKAGE/"demo/inputs/tasks.jsonl")
        raw=read_json(PACKAGE/"demo/replay.json")["advanced"]
        task,= [row for row in tasks.values() if row["rule_id"]=="R048"]
        policy=Auditor(PACKAGE/"build",None).policy["rules"]["R048@3.0"]
        trace={"rule_id":"R048"}
        result=result_from_response(json.loads(raw[task["audit_unit_id"]]["response"]),task,policy,trace)
        sources={(m["material_id"],m["page_index"]):(PACKAGE/"demo/inputs"/m["relative_path"]).read_bytes()
                 for m in task["materials"]}
        with patch("review_identifier_boxes.read_words",side_effect=FileNotFoundError):
            reconcile(result["evidence"],trace,sources)
        self.assertTrue(all("bbox" not in item and "查整张源页" in item["fact"] for item in result["evidence"]))
        self.assertEqual(result["label"],"reject")
        self.assertEqual([x["status"] for x in trace["identifier_localization"]],["ocr_unavailable"]*3)


if __name__=="__main__":
    unittest.main()
