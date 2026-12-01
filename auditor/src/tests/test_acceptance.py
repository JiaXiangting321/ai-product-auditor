from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import os
import unittest
from unittest.mock import patch

from acceptance_gateway import gateway, prepare
from app import Auditor, ROOT, annotate, compile_rule, extract_annotation, infer
import decisions
from fixtures import (LINE, NUMBER, b_task, field, label, matrix, matrix_page, page, proof, r_task)
from protocol.contracts import read_rows
from vision import box, write_rows


class DecisionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policies = {(r["rule_id"], r["version"]): compile_rule(r)
                        for r in read_rows(ROOT / "data" / "rules.jsonl", False)}

    def decide(self, task, *facts):
        return decisions.decide(task, list(zip(task["materials"], facts)),
                                self.policies[(task["rule_id"], task["rule_version"])])

    def test_tag_only_90_mm_and_version_boundary(self):
        for version, expected in (("3.0", "pass"), ("3.1", "reject")):
            task = b_task(version)
            self.assertEqual(self.decide(task, page(label()), page(proof()))["label"], expected)
        task["metadata"]["package_longest_edge_mm"] = 80
        self.assertEqual(self.decide(task, page(label()), page(proof()))["label"], "reject")
        task["metadata"]["package_longest_edge_mm"] = 79
        self.assertEqual(self.decide(task, page(label()), page(proof()))["label"], "pass")

    def test_void_exclusion_and_conflict_precedence(self):
        other = label()
        other["fields"]["number"] = field("QLAB-999999", "材料编号", NUMBER)
        other["validity"] = "void"
        task = b_task()
        self.assertEqual(self.decide(task, page(label(), other), page(proof()))["label"], "pass")
        task["metadata"]["declared_model"] = "different"
        other["validity"] = "active"
        result = self.decide(task, page(label(), other), page(proof()))
        self.assertEqual((result["label"], result["reason_code"]), ("ambiguous", "label_number_conflict"))
        old = proof()
        old["fields"]["end"] = field("2030-02-03", "有效截止日")
        result = self.decide(task, page(label()), page(proof(), old))
        self.assertEqual((result["label"], result["reason_code"]), ("ambiguous", "certificate_period_conflict"))

    def test_certificate_conflict_with_only_one_comparable_endpoint(self):
        for visible, hidden, different_date, same_date in (
            ("end", "start", "2031-06-30", "2031-07-04"),
            ("start", "end", "2031-02-01", "2031-01-01"),
        ):
            with self.subTest(endpoint=visible):
                task = b_task()
                task["materials"].append(dict(task["materials"][1], material_id="second-proof"))
                second = proof()
                second["fields"][hidden] = field(None, decisions.NAMES[hidden], LINE, "unreadable")
                second["fields"][visible] = field(different_date, decisions.NAMES[visible])
                result = self.decide(task, page(label()), page(proof()), page(second))
                self.assertEqual((result["label"], result["reason_code"]),
                                 ("ambiguous", "certificate_period_conflict"))
                cited = {entry["material_id"] for entry in result["evidence"]
                         if decisions.NAMES[visible] in entry["fact"]}
                self.assertEqual(cited, {"proof", "second-proof"})
                second["fields"][visible] = field(same_date, decisions.NAMES[visible])
                self.assertEqual(self.decide(task, page(label()), page(proof()), page(second))["label"], "pass")

    def test_unknown_void_status_can_make_a_certificate_conflict_decisive(self):
        task = b_task()
        task["materials"].append(dict(task["materials"][1], material_id="second-proof"))
        first, second = proof(), proof()
        second["fields"]["end"] = field("2031-07-31", "有效截止日", NUMBER)
        second["validity_bbox"] = LINE
        for validity, expected in (
            ("void", ("pass", "requirements_met")),
            ("active", ("ambiguous", "certificate_period_conflict")),
            ("unknown", ("ambiguous", "certificate_conflict_validity_unknown")),
        ):
            with self.subTest(validity=validity):
                second["validity"] = validity
                result = self.decide(task, page(label()), page(first), page(second))
                self.assertEqual((result["label"], result["reason_code"]), expected)
                if validity == "unknown":
                    citations = result["findings"][0]["evidence"]
                    self.assertEqual({item["material_id"] for item in citations if "有效截止日" in item["fact"]},
                                     {"proof", "second-proof"})
                    self.assertTrue(any(item["material_id"] == "second-proof" and item.get("bbox") == LINE
                                        and "作废状态不可确认" in item["fact"] for item in citations))

        for number, end in (("QLAB-123456", "2031-07-04"), ("QLAB-999999", "2031-07-31")):
            with self.subTest(number=number, end=end):
                second["fields"]["number"] = field(number, "材料编号", NUMBER)
                second["fields"]["end"] = field(end, "有效截止日", NUMBER)
                self.assertEqual(self.decide(task, page(label()), page(first), page(second))["label"], "pass")

        second["fields"]["number"] = first["fields"]["number"]
        task["metadata"]["declared_model"] = "known-mismatch"
        self.assertEqual(self.decide(task, page(label()), page(first), page(second))["label"], "reject")

    def test_unknown_void_status_can_make_a_label_conflict_decisive(self):
        task = b_task()
        active, uncertain = label("package"), label("package")
        uncertain["validity"] = "unknown"
        uncertain["validity_bbox"] = LINE
        uncertain["fields"]["number"] = field("QLAB-999999", "材料编号", NUMBER)
        result = self.decide(task, page(active, uncertain), page(proof()))
        self.assertEqual((result["label"], result["reason_code"]), ("ambiguous", "label_conflict_validity_unknown"))
        self.assertTrue(any("作废状态不可确认" in entry["fact"] and entry.get("bbox") == LINE
                            for entry in result["evidence"]))
        self.assertTrue(all(any(number in entry["fact"] for entry in result["evidence"])
                            for number in ("QLAB-123456", "QLAB-999999")))

        uncertain["validity"] = "void"
        self.assertEqual(self.decide(task, page(active, uncertain), page(proof()))["label"], "pass")
        uncertain["validity"] = "unknown"
        uncertain["fields"]["number"] = field("QLAB-123456", "材料编号", NUMBER)
        self.assertEqual(self.decide(task, page(active, uncertain), page(proof()))["label"], "pass")
        uncertain["fields"]["number"] = field("QLAB-999999", "材料编号", NUMBER)
        task["metadata"]["declared_model"] = "known-mismatch"
        self.assertEqual(self.decide(task, page(active, uncertain), page(proof()))["label"], "reject")

    def test_same_label_and_missing_versus_occlusion(self):
        first, second = label("package"), label("package")
        first["fields"]["model"] = field(None, "型号", LINE, "missing")
        second["fields"]["number"] = field(None, "材料编号", NUMBER, "missing")
        task = b_task()
        self.assertEqual(self.decide(task, page(first, second), page(proof()))["label"], "reject")
        first["fields"]["model"]["status"] = "unreadable"
        self.assertEqual(self.decide(task, page(first), page(proof()))["label"], "ambiguous")

    def test_connection_invalid_date_and_cross_material_number(self):
        task = b_task()
        tag = label()
        tag["connection"] = "unknown"
        self.assertEqual(self.decide(task, page(tag), page(proof()))["label"], "ambiguous")
        wrong = proof()
        wrong["fields"]["end"] = field("2031-02-29", "有效截止日")
        self.assertEqual(self.decide(task, page(tag), page(wrong))["reason_code"], "invalid_date")
        wrong = proof()
        wrong["fields"]["number"] = field("QLAB-654321", "材料编号", NUMBER)
        self.assertEqual(self.decide(task, page(label()), page(wrong))["reason_code"],
                         "cross_material_number_mismatch")
        tag["connection"] = "detached"
        self.assertEqual(self.decide(task, page(tag), page(proof()))["label"], "reject")

    def test_applicability_precedes_visual_requirements(self):
        task = b_task()
        del task["metadata"]["market"]
        self.assertEqual(self.decide(task)["applicability"], "unknown")
        task["metadata"]["category"] = "收纳盒"
        self.assertEqual(self.decide(task)["applicability"], "not_applicable")

    def test_r050_visible_anchors_and_material_reorder(self):
        reordered = matrix()
        reordered["columns"].reverse()
        for cells in reordered["cells"]:
            cells.reverse()
        reordered["rows"].reverse()
        reordered["cells"].reverse()
        task = r_task()
        second = dict(task["materials"][0], material_id="matrix-copy")
        task["materials"].append(second)
        self.assertEqual(self.decide(task, matrix_page(reordered), matrix_page())["label"], "pass")
        task["materials"].reverse()
        self.assertEqual(self.decide(task, matrix_page(), matrix_page(reordered))["label"], "pass")

    def test_r050_mismatch_overrides_other_unreadable_cell(self):
        wrong = matrix(states=(("absent", "present"), ("absent", "unreadable")))
        self.assertEqual(self.decide(r_task(), matrix_page(wrong))["label"], "reject")
        unknown = matrix(states=(("present", "absent"), ("absent", "unreadable")))
        self.assertEqual(self.decide(r_task(), matrix_page(unknown))["label"], "ambiguous")
        missing = matrix(states=(("absent", "absent"), ("absent", "unreadable")))
        self.assertEqual(self.decide(r_task(), matrix_page(missing))["label"], "reject")

    def test_r050_list_and_partial_known_mismatch(self):
        records = [
            {"component": {"value": "B"}, "model": {"value": "x20"}, "status": "present", "bbox": LINE},
            {"component": {"value": "A"}, "model": {"value": "X-10"}, "status": "present", "bbox": NUMBER},
        ]
        document = matrix_page({"kind": "list", "coverage": "complete", "records": records})
        self.assertEqual(self.decide(r_task(), document)["label"], "pass")
        records[0]["component"]["value"] = "C"
        records[0]["model"]["value"] = None
        self.assertEqual(self.decide(r_task(), document)["label"], "reject")

    def test_source_coordinate_conversion(self):
        expected = [.3, .4, .5, .7]
        for actual, value in zip(box([.25, .2, .75, .8], [.2, .3, .6, .8]), expected):
            self.assertAlmostEqual(actual, value)
        self.assertIsNone(box([True, 0, 1, 1]))

    def test_annotation_retains_occlusion_and_invalid_format(self):
        task = b_task()
        tag = label()
        tag["fields"]["model"] = field(None, "型号", LINE, "unreadable")
        tag["fields"]["number"] = field("QLAB-12345", "材料编号", NUMBER)
        observed = [(task["materials"][0], page(tag))]
        target = {"material_id": "tag", "page_index": 1, "target": "提取型号完整文本行"}
        self.assertEqual(extract_annotation(target, observed, decisions),
                         {"value": None, "status": "unreadable", "bbox": LINE})
        target["target"] = "提取材料编号完整文本行"
        self.assertEqual(extract_annotation(target, observed, decisions),
                         {"value": "材料编号:QLAB-12345", "status": "invalid_value", "bbox": NUMBER})


class PipelineTest(unittest.TestCase):
    def test_official_token_limit_parameter(self):
        token_limit_field = "max_completion_tokens"
        with TemporaryDirectory() as temporary:
            run = Path(temporary)
            tasks, responses, _ = prepare(run, token_limit_field)
            with gateway(responses, token_limit_field) as url, patch.dict(
                    os.environ, OPENAI_BASE_URL=url, OPENAI_API_KEY="local-test-only"):
                prediction, trace, _, _ = Auditor(run / "build", None).audit(tasks[0], run)
                self.assertEqual(prediction["label"], "pass")
                self.assertEqual([event["http_status"] for event in trace["calls"]], [200, 200])

    def test_build_infer_annotate_and_cache_binding(self):
        with TemporaryDirectory() as temporary:
            run = Path(temporary)
            tasks, responses, inputs = prepare(run)
            artifacts = run / "build"
            with gateway(responses) as url, patch.dict(os.environ, OPENAI_BASE_URL=url, OPENAI_API_KEY="local-test-only"):
                predictions = run / "predictions.jsonl"
                infer(SimpleNamespace(input=inputs, artifacts=artifacts, out=predictions))
                self.assertEqual([row["label"] for row in read_rows(predictions)], ["pass", "reject", "pass"])
                events = read_rows(run / "predictions.jsonl.trace.jsonl")
                self.assertEqual([trace["call_count"] for trace in events], [2, 2, 1])
                self.assertEqual(events[0]["calls"][0]["usage"]["completion_tokens"], 20)
                moved = deepcopy(tasks[0])
                moved["materials"][0]["material_id"] = "renamed"
                pred, trace, _, _ = Auditor(artifacts, run / "vision-cache").audit(moved, run)
                self.assertEqual(trace["call_count"], 0)
                self.assertTrue(any(proof["material_id"] == "renamed" for proof in pred["evidence"]))
                self.assertFalse(any(proof["material_id"] == "tag" for proof in pred["evidence"]))
                targets = run / "targets.jsonl"
                write_rows(targets, [
                    {"annotation_id": "line", "audit_unit_id": tasks[0]["audit_unit_id"], "material_id": "tag",
                     "page_index": 1, "target": "提取型号完整文本行，包含字段名。"},
                    {"annotation_id": "cell", "audit_unit_id": tasks[2]["audit_unit_id"], "material_id": "matrix",
                     "page_index": 1, "target": "提取组件 A 和型号 X-20 的交叉格。"},
                ])
                annotations = run / "annotations.jsonl"
                annotate(SimpleNamespace(input=inputs, targets=targets, artifacts=artifacts, out=annotations))
                a, b = read_rows(annotations)
                self.assertEqual((a["value"], a["status"], a["bbox"]), ("型号:SYN-9", "value", LINE))
                self.assertEqual((b["value"], b["status"], b["label"]), ("无记录", "value", "pass"))
                missing_task = deepcopy(tasks[0])
                missing_task["materials"][0]["relative_path"] = "assets/missing.png"
                pred, _, _, _ = Auditor(artifacts, None).audit(missing_task, run)
                self.assertEqual(pred["error_code"], "material_unavailable")
                with patch.dict(os.environ, OPENAI_API_KEY=""):
                    pred, trace, _, _ = Auditor(artifacts, None).audit(tasks[0], run)
                    self.assertEqual((pred["label"], pred["error_code"], trace["call_count"]),
                                     (None, "api_key_missing", 0))
                responses.clear()
                pred, trace, _, _ = Auditor(artifacts, None).audit(tasks[0], run)
                self.assertEqual((pred["label"], pred["error_code"], trace["call_count"]),
                                 (None, "model_http_error", 1))
                self.assertEqual(trace["calls"][0]["http_status"], 422)
            with (artifacts / "engine" / "policy.json").open("a", encoding="utf8") as stream:
                stream.write(" ")
            with self.assertRaisesRegex(ValueError, "frozen engine"):
                Auditor(artifacts, None)


if __name__ == "__main__":
    unittest.main()
