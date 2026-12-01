import json
import unittest

from advanced import parse_review_message, result_from_response


class CarrierJsonRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.task = {"rule_id":"R060", "materials":[
            {"material_id":"source-a","page_index":2,"role":"package_photos"}]}
        self.box = "[0.1,0.2,0.4,0.5]"
        self.row = {"material_id":"source-a","page_index":2,
                    "package":{"coverage":"complete","bbox":[0,0,1,1],
                               "fields":[{"name":"批次","value":'K}]"bbox":[0,0,1,1}',"bbox":json.loads(self.box)}]},
                    "tag":{"coverage":"not_shown","bbox":None,"fields":[]}}
        self.raw = {"model_pages":[self.row]}

    def encode(self):
        return json.dumps(self.raw, ensure_ascii=False, separators=(",",":"))

    def test_single_and_combined_punctuation_changes(self):
        text = self.encode()
        broken = text.replace(self.box + "}", self.box[:-1] + "}")
        for source, count in ((text,0), (broken,1), (text[:-2]+"}"+text[-2:],1),
                              (broken[:-2]+"}"+broken[-2:],2)):
            event = {}
            with self.subTest(count=count):
                self.assertEqual(parse_review_message(source,self.task,event), self.raw)
                self.assertEqual(len(event.get("json_recovery",{}).get("edits",[])), count)
                self.assertEqual(bool(event),bool(count))

    def test_no_inferred_values_or_ambiguous_repair(self):
        text = self.encode()
        bad = text.replace(self.box+"}",self.box[:-1]+"}")
        for message in (text[:-1], bad.replace('"value":','"value2":'), bad.replace('source-a','bad-source'),
                        bad.replace(self.box[:-1]+'}', '[0.1,0.2,0.4}'), bad.replace('0.4,0.5}', '1.2,0.5}'),
                        bad.replace('"name":','"name":"first","name":'), bad+' trailing',
                        bad.replace('"page_index":2','"page_index":NaN')):
            with self.subTest(message=message), self.assertRaises(ValueError):
                parse_review_message(message, self.task, {})
        with self.assertRaises(ValueError):
            parse_review_message(bad, dict(self.task,rule_id="R005"), {})

    def test_unreadable_value_stays_unknown_after_repair(self):
        line = self.row["package"]["fields"][0]
        line.update(name="型号",value=None)
        broken = self.encode().replace(self.box+"}",self.box[:-1]+"}")
        raw = parse_review_message(broken,self.task,{})
        rule = {"rule_id":"R060","rule_text":"fixture"}
        self.assertIsNone(raw["model_pages"][0]["package"]["fields"][0]["value"])
        self.assertEqual(result_from_response(raw,self.task,rule,{})["label"],"ambiguous")
