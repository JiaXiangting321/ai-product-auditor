from io import BytesIO
import unittest

from PIL import Image, ImageDraw, ImageFont

from advanced import result_from_response
from unreadable_regions import refine_unreadable


def panel(x, y, spacing, *, mask=True, label=True):
    image = Image.new("RGB", (760, 450), "#fcfbf8")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("DejaVuSans.ttf", 23)
    draw.line((x-8, y-spacing, x-8, y+spacing), fill="#243340", width=2)
    if label:
        draw.text((x, y+1), "FIELD:", fill="#18232c", font=font)
    draw.text((x, y-spacing+1), "ABOVE 101", fill="#18232c", font=font)
    draw.text((x, y+spacing+1), "BELOW 288", fill="#18232c", font=font)
    cover = (x+93,y,x+182,y+28)
    if mask:
        draw.rectangle(cover, fill="#989b99")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    left, top, right, bottom = cover
    return buffer.getvalue(), [left/760, top/450, (right+1)/760, (bottom+1)/450]


class UnreadableRegionTest(unittest.TestCase):
    def test_row_moves_with_mask_and_excludes_adjacent_rows(self):
        for x, y, spacing in ((65, 90, 40), (300, 245, 61), (420, 170, 48)):
            with self.subTest(x=x,y=y,spacing=spacing):
                raw, hint = panel(x,y,spacing)
                box, status = refine_unreadable(raw, hint, [])
                self.assertEqual(status, "mask_row")
                self.assertLessEqual(box[0]*760, x+2)
                self.assertLessEqual(box[1]*450, y)
                self.assertGreaterEqual(box[2], hint[2])
                self.assertGreaterEqual(box[3], hint[3])
                self.assertGreater(box[1]*450, y-spacing+30)
                self.assertLess(box[3]*450, y+spacing)

    def test_unclear_area_returns_page_only(self):
        for options in ({"mask": False}, {"label": False}):
            raw, hint = panel(120,160,50,**options)
            self.assertEqual(refine_unreadable(raw,hint,[]), (None,"mask_row_unconfirmed"))
        raw, hint = panel(120,160,50)
        adjacent = [120/760, 160/450, 202/760, 185/450]
        self.assertEqual(refine_unreadable(raw,hint,[adjacent]), (None,"adjacent_field_overlap"))

    def test_r060_source_page_preserves_unknown_tag_transcription(self):
        task = {"materials": [{"material_id": "mat", "page_index": 2, "role": "package_photos"}]}
        response = {"model_pages": [{"material_id": "mat", "page_index": 2,
            "package": {"status": "missing", "value": None, "bbox": [.1,.1,.8,.8]},
            "tag": {"status": "unknown", "value": None, "bbox": [.3,.4,.5,.6]}}]}
        trace = {}
        decision = result_from_response(response, task, {"rule_id": "R060", "rule_text": "rule"}, trace)
        proof, = decision["evidence"]
        self.assertEqual(decision["label"], "ambiguous")
        self.assertEqual(proof["page_index"], 2)
        self.assertNotIn("bbox", proof)
        self.assertEqual(trace["structured_review"]["facts"], response["model_pages"])
