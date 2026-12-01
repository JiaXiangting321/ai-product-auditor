from copy import deepcopy
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from PIL import Image

from advanced import request_content, result_from_response
from annotation_facts import source_pages
from label_coordinates import normalize_label_page


def png(size):
    stream = BytesIO()
    Image.new("RGB", size).save(stream, format="PNG")
    return stream.getvalue()


def label_page():
    return {
        "material_id": "m-a", "page_index": 2, "complete": True, "bbox": [0, 0, 200, 100],
        "labels": [{"bbox": [0, 0, 100, 80], "boundary": "clear",
                    "model": {"value": "M", "status": "readable", "bbox": [10, 10, 20, 20]},
                    "number": {"value": None, "status": "missing", "bbox": None}}],
    }


class LabelCoordinatesTest(unittest.TestCase):
    def test_explicit_fractional_pixels_and_immutable_input(self):
        page = dict(label_page(), bbox_unit="pixels")
        page["labels"][0]["model"]["bbox"][0] = 10.5
        original = deepcopy(page)
        norm, log = normalize_label_page(page, (200, 100))
        self.assertEqual(page, original)
        self.assertEqual(norm["labels"][0]["model"]["bbox"], [.0525, .1, .1, .2])
        self.assertIsNone(norm["labels"][0]["number"]["bbox"])
        self.assertEqual(log["declared_unit"], "pixels")
        self.assertEqual(log["boxes"][-1]["original"], [10.5, 10, 20, 20])

    def test_legacy_and_explicit_normalized(self):
        norm, log = normalize_label_page(label_page(), (200, 100))
        self.assertEqual(log["interpreted_unit"], "pixels")
        for explicit in (True, False):
            page = deepcopy(norm)
            if not explicit:
                page.pop("bbox_unit")
            result, log = normalize_label_page(page, None)
            self.assertEqual(result, norm)
            self.assertEqual(log["interpreted_unit"], "normalized")

    def test_malformed_field_does_not_erase_other_boxes(self):
        for bad in ([1, 2, 9], [1, 2, 9, 9, 8], [2, 3, 1, 5], [True, 2, 3, 4],
                    ["1", 2, 3, 4], [1, float("nan"), 3, 4], [1, 2, 3, 101]):
            with self.subTest(bad=bad):
                page = dict(label_page(), bbox_unit="pixels")
                page["labels"][0]["model"]["bbox"] = bad
                norm, _ = normalize_label_page(page, (200, 100))
                self.assertEqual(norm["labels"][0]["model"], dict(status="unknown", value=None, bbox=None))
                self.assertEqual(norm["labels"][0]["boundary"], "clear")
                self.assertTrue(norm["complete"])

    def test_mixed_units_and_unknown_declared_unit(self):
        page = label_page()
        page["labels"][0]["model"]["bbox"] = [.1, .2, .3, .4]
        norm, _ = normalize_label_page(page, (200, 100))
        self.assertFalse(norm["complete"])
        self.assertEqual(norm["labels"][0]["model"]["bbox"], [.1, .2, .3, .4])
        for unit, dimensions in (("points", (200, 100)), ("pixels", None)):
            norm, _ = normalize_label_page(dict(page, bbox_unit=unit, image_width=200, image_height=100), dimensions)
            self.assertFalse(norm["complete"])
            self.assertIsNone(norm["labels"][0]["model"]["value"])

    def test_two_sources_share_id_and_rows_arrive_out_of_order(self):
        rows = [dict(label_page(), page_index=i, bbox_unit="pixels") for i in (2, 1)]
        mats = [{"material_id": "m-a", "page_index": i, "role": "package_photos"} for i in (1, 2)]
        sources = {("m-a", 1): png((200, 100)), ("m-a", 2): png((400, 200))}
        task, trace = {"materials": mats}, {}
        pred = result_from_response({"label_pages": rows}, task, {"rule_id":"R021", "rule_text":"test"},
                                    trace, source_images=sources)
        self.assertEqual(pred["label"], "reject")
        self.assertEqual([e["bbox"] for e in pred["evidence"]], [[0, 0, .5, .8], [0, 0, .25, .4]])
        regions = [p[1]["annotation_regions"] for p in source_pages(task, trace)]
        self.assertEqual([[r["bbox"] for r in page if r["value"]=="M"] for page in regions],
                         [[[.05, .1, .1, .2]], [[.025, .05, .05, .1]]])

    def test_request_declares_unit_and_transmitted_dimensions(self):
        mat = {"material_id": "m-a", "page_index": 2, "role": "package_photos"}
        policy = {"general":"", "supplement":"", "vision":{"image_detail":"high"}}
        blob = png((191, 87))
        for rid in ("R021", "R060"):
            with patch("advanced.material_image", return_value=(blob, "image/png")):
                sources = {}
                content = request_content({"materials":[mat]}, None,
                                          {"rule_id":rid, "version":"3.0", "rule_text":""}, policy, sources)
                ref = json.loads(content[-2]["text"])
                self.assertEqual("image_width" in ref, rid=="R021")
                if rid=="R021":
                    self.assertIn("bbox_unit", content[0]["text"])
                    self.assertEqual((ref["image_width"], ref["image_height"]), (191, 87))
                self.assertEqual(sources["m-a", 2], blob)
