import unittest

from numeric_rules import observations


class RatioTranscriptionTest(unittest.TestCase):
    def observe(self, value, unit="%", status="readable", field="ratio"):
        rid = "R040" if field == "ratio" else "R037"
        task = {"materials": [{"material_id":"page","page_index":1,"role":"package_photos"}]}
        rule = {"rule_id":rid,"rule_text":"fixture","numeric_policy":{"fields":[field],"units":{unit:1}}}
        fact = dict(field=field, name="甲", value=value, unit=unit, status=status,
                    material_id="page",page_index=1,bbox=[0,0,1,1])
        return observations({"parameter_facts":[fact]},task,rule)[(field,"甲" if field=="ratio" else None)][0]

    def test_explicit_suffix_preserves_magnitude_and_unknown(self):
        for value, expected in [("50","50"),("50%","50"),("0%","0"),("0.5 %","0.5"),("５０％","50")]:
            with self.subTest(value=value):
                self.assertEqual(self.observe(value)[:3],("readable",expected,"%"))
        self.assertEqual(self.observe(None, None, "unreadable")[:3], ("unreadable",None,None))

    def test_rejects_malformed_or_conflicting_suffix(self):
        for value in ["50%%", "%50", "5%0", "50g", "1e2%"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.observe(value)
        with self.assertRaises(ValueError):
            self.observe("50%", "g")
        with self.assertRaises(ValueError):
            self.observe("50%", "mL", field="capacity")
        with self.assertRaises(ValueError):
            self.observe("0%", "%", "unreadable")
