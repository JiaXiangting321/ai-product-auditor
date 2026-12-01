from copy import deepcopy
import json
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from advanced import compare_face_weights, review
from response_diagnostics import ResponseFieldError


class WeightReview(unittest.TestCase):
    def setUp(self):
        self.rule = dict(rule_id="R041", version="3.0", rule_text=(
            "包装正面与背面标称重量换算为 g 后，相差不得超过较大值的 1%。两个值均须大于零，恰好 1% 允许。"))
        self.task = {"materials": [
            dict(material_id=k, page_index=1, role="package_photos") for k in ["m1", "m2"]],
            "metadata": {"material_context": {"m1":{"face_id":"back"}, "m2":{"face_id":"front"}}}}
        self.weights = [dict(material_id="m1",page_index=1,value="0.750",unit="kg"),
                        dict(material_id="m2",page_index=1,value="742.5",unit="g")]

    def test_boundary_sign_units_and_material_binding(self):
        for value, expected in [("742.5","pass"), ("742.50001","pass"), ("742.49999","reject"),
                                ("0","reject"), ("-1","reject")]:
            with self.subTest(value=value):
                self.weights[1]["value"] = value
                result = compare_face_weights({"weights": self.weights[::-1]}, self.task, self.rule)
                self.assertEqual(result["label"], expected)
                self.assertEqual([e["material_id"] for e in result["evidence"]], ["m2","m1"])
        invalid = deepcopy(self.weights)
        invalid[0]["material_id"] = "other"
        with self.assertRaises(ValueError):
            compare_face_weights({"weights": invalid},self.task,self.rule)
        self.assertIsNone(compare_face_weights({"weights":[]}, self.task,self.rule))

    def test_review_uses_numeric_result_and_records_original_model_label(self):
        policy = dict(general="",supplement="",vision={"image_detail":"high"})
        raw = dict(weights=self.weights,label="reject",reason="应通过",reason_code="model_review",
                   evidence=[],applicability="applicable")
        vision = Mock(config={"model":"fixture"})
        vision.complete.return_value = json.dumps(raw)
        trace = {"calls":[]}
        with patch("advanced.material_image",return_value=(b"fixture","image/png")):
            result = review(self.task,Path("."),self.rule,policy,vision,trace)
        self.assertEqual(result["label"],"pass")
        self.assertEqual(trace["weight_check"]["model_label"],"reject")
        prompt = vision.complete.call_args.args[0][0]["text"]
        for token in ["R041", "3.0", self.rule["rule_text"]]:
            self.assertIn(token,prompt)

    def test_invalid_optional_box_downgrades_only_its_source_citation(self):
        invalid_box = [130, 231, 370, 263]
        valid_box = [.2, .3, .4, .5]
        self.weights[0]["bbox"] = invalid_box
        self.weights[1]["bbox"] = valid_box
        trace = {"calls": []}
        vision = Mock(config={"model": "fixture"})
        vision.complete.return_value = json.dumps({"weights": self.weights})
        policy = dict(general="", supplement="", vision={"image_detail": "high"})
        with patch("advanced.material_image", return_value=(b"fixture", "image/png")):
            result = review(self.task, Path("."), self.rule, policy, vision, trace)
        self.assertEqual(result["label"], "pass")
        self.assertNotIn("bbox", result["evidence"][0])
        self.assertIn("仅能定位至源页", result["evidence"][0]["fact"])
        self.assertEqual(result["evidence"][1]["bbox"], valid_box)
        self.assertEqual(trace["weight_check"]["weights"][0]["bbox"], invalid_box)
        self.assertEqual(trace["weight_check"]["field_diagnostics"][0]["resolution"], "source_page_only")

    def test_missing_face_does_not_hide_an_invalid_source(self):
        for key, value in (("material_id", "unknown-material"), ("page_index", 2)):
            with self.subTest(key=key):
                invalid = dict(self.weights[0], bbox=[130, 231, 370, 263])
                invalid[key] = value
                with self.assertRaises(ResponseFieldError) as caught:
                    compare_face_weights({"weights": [invalid]}, self.task, self.rule)
                self.assertEqual(caught.exception.path, f"$.weights[0].{key}")

class TransportDiagnostic(unittest.TestCase):
    def test_reset_records_type_and_errno_without_exception_text(self):
        import errno
        import os
        from urllib.error import URLError
        from app import ROOT, build_config
        from vision import AuditError, Vision
        event = {}
        with patch.dict(os.environ, OPENAI_BASE_URL="https://fixture.invalid/v1", OPENAI_API_KEY="fixture-key"):
            vision = Vision(build_config(ROOT/"config.luna.json"), {}, None)
            vision.opener = Mock()
            vision.opener.open.side_effect = URLError(ConnectionResetError(errno.ECONNRESET, "sensitive-detail"))
            with self.assertRaises(AuditError) as caught:
                vision.complete([],event)
        self.assertEqual(caught.exception.code, "model_connection_error")
        self.assertEqual(event["transport_exception"], "ConnectionResetError")
        self.assertEqual(event["transport_errno"], errno.ECONNRESET)
        self.assertNotIn("sensitive-detail", json.dumps(event))
