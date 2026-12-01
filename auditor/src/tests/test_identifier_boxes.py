import io
import unittest
from unittest.mock import patch

from PIL import Image
from review_identifier_boxes import reconcile, refine


class IdentifierBoxesTest(unittest.TestCase):
    def setUp(self):
        self.lines = {"first": [("No.", (5, 10, 18, 19)), ("A-127", (22, 11, 60, 20))],
                      "second": [("A-128", (22, 40, 60, 49))]}

    def test_narrow_and_truncated(self):
        for original in ([22, 18, 60, 21], [6, 6, 50, 21]):
            status, box = refine(self.lines, "A-127", original, 80, 60)
            self.assertEqual(status, "expanded_from_source")
            self.assertLessEqual(box[0], 5)
            self.assertGreaterEqual(box[2], 60)
            self.assertLess(box[3], 40)

    def test_valid_box_and_uncertain_matches(self):
        box = [0, 0, 70, 26]
        self.assertEqual(refine(self.lines, "A-127", box, 80, 60), ("contains_identifier", box))
        for text in ["A-12", "A-128"]:
            self.assertEqual(refine(self.lines, text, box, 80, 60), ("needs_review", box))
        self.lines["duplicate"] = [("A-127", (20, 22, 59, 24))]
        self.assertEqual(refine(self.lines, "A-127", box, 80, 60), ("needs_review", box))

    def test_runtime_retains_unverified_boxes_and_handles_source_failures(self):
        image = io.BytesIO()
        Image.new("RGB",(80,60),"white").save(image,format="PNG")
        source={("package",1):image.getvalue()}
        box=[.275,.30,.75,.35]
        for expected,raw,side_effect,match in [
            ("expanded_from_source",source,None,self.lines),
            ("source_page_unavailable",{("package",2):image.getvalue()},None,self.lines),
            ("ocr_unavailable",source,FileNotFoundError("tesseract"),None),
            ("no_intersection",source,None,{"other page":[("A-127",(22,40,60,49))]}),
            ("multiple_intersections",source,None,self.lines|{"duplicate":[("A-127",(25,17,56,22))]}),
        ]:
            with self.subTest(expected=expected):
                trace={"structured_review":{"schema":"model_pages","facts":[dict(
                    material_id="package",page_index=1,
                    package=dict(status="readable",value="A-127",bbox=box),tag={"status":"missing"})]}}
                final=[dict(material_id="package",page_index=1,fact="型号为 A-127。",bbox=box),
                       dict(material_id="package",page_index=1,fact="附签未见型号。",bbox=[0,0,1,1])]
                with patch("review_identifier_boxes.read_words",side_effect=side_effect,return_value=match):
                    reconcile(final,trace,raw)
                row,=trace["identifier_localization"]
                self.assertEqual(row["status"],expected)
                self.assertEqual(row["model_bbox"],box)
                self.assertEqual(final[0]["bbox"],row["final_bbox"])
                self.assertEqual(final[0]["bbox"]!=box,expected=="expanded_from_source")
                self.assertEqual(final[1]["bbox"],[0,0,1,1])
