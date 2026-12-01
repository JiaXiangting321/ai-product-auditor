"""Build and infer with synthetic visual facts, through the ordinary entry points."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import ROOT, build, infer
from fixtures import BOX, LINE, NUMBER, fixture_files, material
from protocol.contracts import read_rows
from vision import Vision, write_rows


def reading(status, value=None, bbox=LINE, **fields):
    return dict(status=status, value=value, bbox=bbox, **fields)


def page(mid, **facts):
    return dict(material_id=mid, page_index=1, **facts)


class AdvancedPipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        fixture_files(cls.root)
        cls.artifact = cls.root/"build"
        build(SimpleNamespace(rules=ROOT/"data/competition-rules.jsonl", config=ROOT/"config.luna.json", out=cls.artifact))

    def run_fact(self, rule, schema, facts, metadata=None, pages=("primary",), old_label="reject"):
        task = dict(audit_unit_id=f"fixture-{rule}", sample_id="fixture", rule_id=rule,
                    rule_version="3.0", review_date="2030-07-12", metadata=metadata or {},
                    materials=[material(mid, "package_photos", i) for i, mid in enumerate(pages)])
        write_rows(self.root/"tasks.jsonl", [task])
        response = dict(label=old_label, applicability="applicable", reason="旧模型理由与事实无关",
                        reason_code="model_review", evidence=[])
        if schema is not None:
            response[schema] = facts
        def simulated(_vision, content, event):
            first = content[0]["text"].split("\n本任务指定的版本与原文\n", 1)[1]
            identity, _ = json.JSONDecoder().raw_decode(first)
            self.assertEqual(set(identity), {"rule_id", "rule_version", "rule_text"})
            self.assertEqual((identity["rule_id"], identity["rule_version"]), (rule, "3.0"))
            self.assertIn(identity["rule_text"], (ROOT/"data/competition-rules.jsonl").read_text(encoding="utf-8"))
            if schema:
                self.assertIn(schema, first)
            event["call_count"] = 1
            return json.dumps(response)
        with patch.object(Vision, "complete", simulated):
            infer(SimpleNamespace(input=self.root/"tasks.jsonl", artifacts=self.artifact,
                                  out=self.root/"predictions.jsonl"))
        prediction, = read_rows(self.root/"predictions.jsonl", False)
        trace, = read_rows(self.root/"predictions.jsonl.trace.jsonl", False)
        return prediction, trace

    def assert_decision(self, answer, label, reason_code):
        prediction, _ = answer
        self.assertEqual(prediction["execution_status"], "completed", prediction)
        self.assertEqual((prediction["label"], prediction["reason_code"]), (label, reason_code))
        self.assertTrue(prediction["evidence"])
        self.assertTrue(all(e["page_index"] == 1 and e.get("bbox") for e in prediction["evidence"]))

    def test_r041_exact_resolution_of_conflicting_label(self):
        metadata = {"material_context": {"primary": {"face_id": "front"}, "second": {"face_id": "back"}}}
        for value, expected in [("742.5", "pass"), ("742.49999", "reject"), ("750", "pass"), ("0", "reject"), ("-1", "reject")]:
            with self.subTest(value=value):
                weights = [page("second", value="0.750", unit="kg", bbox=NUMBER),
                           page("primary", value=value, unit="g", bbox=LINE)]
                result = self.run_fact("R041", "weights", weights, metadata, ("second", "primary"))
                self.assert_decision(result, expected, "weight_tolerance_"+expected)
                self.assertEqual(result[1]["weight_check"]["model_label"], "reject")
                self.assertEqual({proof["material_id"] for proof in result[0]["evidence"]}, {"primary", "second"})
                self.assertEqual(result[0]["reason"].endswith("以内（含边界）。"), expected == "pass")

    def test_r005_same_different_unknown_and_order(self):
        primary = page("primary", target=reading("occluded"), anchors=[reading("readable", "Q-21", NUMBER, name="材料编号")])
        for state, value, label, code in [
            ("readable", "Q-21", "pass", "r005_same_identity"),
            ("readable", "Q-22", "reject", "r005_different_identity"),
            ("unreadable", None, "ambiguous", "r005_identity_unknown"),
        ]:
            with self.subTest(state=state, value=value):
                second = page("second", target=reading("readable", "SYN-7"),
                              anchors=[reading(state, value, NUMBER, name="材料编号")])
                result = self.run_fact("R005", "occlusion_pages", [second, primary],
                                       {"target_field":"型号"}, ("second", "primary"))
                self.assert_decision(result, label, code)
                self.assertEqual({p["material_id"] for p in result[0]["evidence"]}, {"primary", "second"})
                self.assertEqual(result[0]["evidence"],
                    self.run_fact("R005", "occlusion_pages", [primary, second],
                                  {"target_field":"型号"}, ("primary", "second"))[0]["evidence"])

    def test_r021_boundary_missing_split_and_unreadable(self):
        def label(model, number, boundary="clear"):
            return dict(boundary=boundary, bbox=BOX, model=model, number=number)
        model, number, missing = reading("readable", "SYN-7"), reading("readable", "Q-21", NUMBER), reading("missing")
        for labels, expected, code in [
            ([label(model, number)], "pass", "r021_same_label"),
            ([label(model, missing)], "reject", "r021_label_fields_missing"),
            ([label(model, missing), label(missing, number)], "reject", "r021_label_fields_missing"),
            ([label(model, reading("unreadable"))], "ambiguous", "r021_label_unknown"),
            ([label(model, number, "unclear")], "ambiguous", "r021_label_unknown"),
        ]:
            with self.subTest(labels=labels):
                result=self.run_fact("R021","label_pages",[page("primary",complete=True,bbox=BOX,labels=labels)])
                self.assert_decision(result, expected, code)

    def test_r035_language_and_case_boundary(self):
        for mode, lines, coverage, label, code in [
            ("中文", ["保持干燥"], True, "pass", "r035_required_text"),
            ("英文", ["Keep dry"], True, "pass", "r035_required_text"),
            ("英文", ["keep dry"], True, "reject", "r035_required_text_missing"),
            ("英文", ["保持干燥"], True, "reject", "r035_required_text_missing"),
            ("双语", ["保持干燥", "Keep dry"], True, "pass", "r035_required_text"),
            ("双语", ["保持干燥"], False, "ambiguous", "r035_text_unknown"),
        ]:
            with self.subTest(mode=mode, lines=lines):
                result=self.run_fact("R035","text_pages",[page("primary",complete=coverage,bbox=BOX,
                    lines=[dict(text=text,bbox=LINE) for text in lines])],{"language_mode":mode})
                self.assert_decision(result,label,code)

    def test_r060_package_tag_missing_and_occluded(self):
        model=reading("readable","SYN-7",field_name="型号")
        missing, unreadable=reading("missing",bbox=BOX),reading("unreadable")
        for package,tag,label,code in [
            (model, missing, "pass", "r060_model_on_package"),
            (missing, model, "ambiguous", "r060_size_threshold_unknown"),
            (missing, missing, "reject", "r060_model_missing_both"),
            (unreadable, missing, "ambiguous", "r060_model_location_unknown"),
        ]:
            with self.subTest(package=package,tag=tag):
                result=self.run_fact("R060","model_pages",[page("primary",package=package,tag=tag)])
                self.assert_decision(result,label,code)
        batch=self.run_fact("R060","model_pages",[page("primary",
                                  package=reading("readable","LOT-3",field_name="批次"),tag=missing)])
        self.assert_decision(batch,"ambiguous","r060_model_location_unknown")
        self.assertIn("批次",batch[0]["evidence"][0]["fact"])

    def test_r035_pixel_boxes_are_not_mistaken_for_normalized_evidence(self):
        pixels = [115, 210, 1291, 314]
        rows = [page("primary",complete=True,bbox=pixels,lines=[dict(text="保持干燥",bbox=[129,231,256,263])])]
        accepted,_ = self.run_fact("R035","text_pages",rows,{"language_mode":"中文"})
        self.assertEqual(accepted["label"],"pass")
        self.assertNotIn("bbox",accepted["evidence"][0])
        missing,_ = self.run_fact("R035","text_pages",rows,{"language_mode":"英文"})
        self.assertEqual(missing["label"],"ambiguous")
        self.assertNotIn("bbox",missing["evidence"][0])

    def test_legacy_or_wrong_source_cannot_manufacture_structured_decision(self):
        old=self.run_fact("R021",None,None)
        self.assertEqual(old[0]["error_code"],"invalid_model_response")
        bad = page("another", complete=True, bbox=BOX, labels=[])
        self.assertEqual(self.run_fact("R021","label_pages",[bad])[0]["error_code"],"invalid_model_response")
