import json
import unittest
from unittest.mock import Mock

from advanced import review
from annotation_facts import source_pages
from app import ROOT
from vision import normalize, parse_page_message, read_json


def malformed_matrix(change=lambda cells: cells):
    def anchor(name, box):
        return {"value": name, "bbox": box}
    xs, ys = [.12, .37, .62], [.25, .75]
    cells = [{"bbox": [x-.09, y-.10, x+.09, y+.10],
              "status": "unreadable" if j == 1 else "absent"} for y in ys for j, x in enumerate(xs)]
    table = {"kind": "matrix", "coverage": "complete", "bbox": None,
             "rows": [anchor(str(i), [.01,y-.01,.04,y+.01]) for i,y in enumerate(ys)],
             "columns": [anchor(str(i), [x-.01,.01,x+.01,.04]) for i,x in enumerate(xs)],
             "legend": {"present": "yes", "absent": "no"}, "cells": [change(cells)]}
    message = json.dumps({"coverage":"complete","tables":[table]})
    return message[:-4] + "}]}]}"


class MatrixRecoveryTest(unittest.TestCase):
    def test_unequal_dimensions_and_shuffled_cells(self):
        event = {}
        raw = parse_page_message(malformed_matrix(lambda cells: cells[::-1]), "R050", event)
        page = normalize(raw, "R050", "certificate_pages")
        self.assertEqual([row[1]["status"] for row in page["tables"][0]["cells"]], ["unreadable"] * 2)
        self.assertIn("matrix_response_recovery", event)

    def test_no_guessing_truncation_duplicates_missing_cells_or_ambiguous_axis(self):
        original = malformed_matrix()
        for text in [original[:-1], malformed_matrix(lambda c: c[:-1]),
                     malformed_matrix(lambda c: [c[1], *c[1:]]),
                     malformed_matrix(lambda c: [dict(c[0], bbox=[0,.1,1,.6]), *c[1:]]),
                     original.replace('"kind":', '"kind": "list", "kind":')]:
            with self.subTest(text=text[-12:]), self.assertRaises(ValueError):
                parse_page_message(text, "R050", {})
        with self.assertRaises(ValueError):
            parse_page_message(original, "B001", {})


class CarrierInventoryTest(unittest.TestCase):
    def test_inventory_through_review_and_annotation(self):
        package = ROOT.parent
        inputs = package / "demo/inputs"
        task = json.loads((inputs/"tasks.jsonl").read_text().splitlines()[0])
        material = task["materials"][0]
        task = dict(task, rule_id="R060", materials=[dict(material, role="package_photos")])
        policy = read_json(package/"build/engine/policy.json")
        rule = policy["rules"]["R060@3.0"]
        def scan(coverage, name=None, value=None, outside=False):
            box = [.8,.3,.9,.4] if outside else [.2,.3,.4,.4]
            return dict(coverage=coverage, bbox=[.1,.2,.7,.6], fields=[] if name is None
                        else [dict(name=name, value=value, bbox=box)])
        lot = scan("complete", "批次", "K18")
        model = scan("complete", "型号", "ZX-12")
        for body, tag, label, has_model in [
            (lot, lot, "reject", False), (model, lot, "pass", True),
            (lot, model, "ambiguous", True), (scan("partial", "批次", "K18"), lot, "ambiguous", False),
            (scan("complete","型号","ZX-12",True), lot,"ambiguous",False)
        ]:
            with self.subTest(label=label, body=body):
                row = {"material_id":material["material_id"],"page_index":material["page_index"],
                       "package":body,"tag":tag}
                gateway = Mock(config=policy["vision"])
                gateway.complete.return_value = json.dumps({"model_pages":[row]})
                trace = {"calls":[]}
                result = review(task, inputs, rule, policy, gateway, trace)
                self.assertEqual(result["label"], label)
                facts = source_pages(task, trace)[0][1]["annotation_regions"]
                self.assertEqual(any(f["value"] == "ZX-12" for f in facts), has_model)
                if tag is model:
                    self.assertIn("未定义", result["reason"])
                    self.assertNotIn("bbox", result["evidence"][0])
