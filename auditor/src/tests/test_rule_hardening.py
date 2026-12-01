import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from advanced import result_from_response, review
from app import ROOT
from matrix_geometry import reconcile_page
from vision import AuditError, Vision
from vision import read_json,normalize


def row(page,status,value):
    return dict(material_id=page["material_id"],page_index=page["page_index"],
                batch=dict(status=status,value=value,bbox=[.1,.2,.4,.3]))


class HardeningTest(unittest.TestCase):
    def setUp(self):
        self.package=ROOT.parent
        self.inputs=self.package/"demo/inputs"
        self.tasks=[json.loads(line) for line in (self.inputs/"tasks.jsonl").read_text().splitlines()]
        self.rules=read_json(self.package/"build/engine/policy.json")["rules"]

    def test_batch_calendar_separator_and_unreadable(self):
        task=dict(self.tasks[0],rule_id="R014")
        rule=self.rules["R014@3.0"]
        for value,status,expected in (("19000229-009","readable","reject"),("20000229-009","readable","pass"),
                                      ("24000229-12","readable","reject"),("24000229－012","readable","reject"),
                                      (None,"unreadable","ambiguous")):
            raw={"batch_pages":[row(m,status,value) for m in task["materials"]]}
            with self.subTest(value=value):
                self.assertEqual(result_from_response(raw,task,rule,{})["label"],expected)

    def test_primary_is_not_the_compatible_model(self):
        task=dict(self.tasks[0],rule_id="R010",metadata={"declared_model":"AB-08"})
        rule=self.rules["R010@3.0"]
        def fact(s,v):
            return dict(status=s,value=v,bbox=[.1,.2,.4,.3])
        for primary,status,compatible,expected in (("ab 08","readable","XY-22","pass"),
                                                     ("AB-O8","readable","AB-08","reject"),
                                                     (None,"unreadable","AB-08","ambiguous")):
            raw={"model_identity_pages":[dict(material_id=m["material_id"],page_index=1,
                primary=fact(status,primary),compatible=fact("readable",[compatible])) for m in task["materials"]]}
            self.assertEqual(result_from_response(raw,task,rule,{})["label"],expected)

    def test_wrong_weight_source_still_retains_safe_body_and_exact_field(self):
        task=self.tasks[0]
        rule=self.rules["R041@3.0"]
        weight=[dict(material_id=m["material_id"],page_index=m["page_index"],value="750",unit="g")
                for m in task["materials"]]
        weight[0]["bbox"]=[10,20,40,50]
        weight[0]["page_index"] += 1
        plain="simulated-sensitive-content"
        answer=json.dumps({"weights":weight,"authorization":plain,"secret":"another-demo"})
        with TemporaryDirectory() as temp, patch.dict(os.environ,OPENAI_API_KEY=plain):
            output=Path(temp)
            config=read_json(ROOT/"config.json") | {"cache":False}
            vision=Vision(config,{},output/"vision-cache")
            trace={"calls":[]}
            with patch.object(vision,"complete",return_value=answer) as complete:
                with self.assertRaises(AuditError) as ctx:
                    review(task,self.inputs,rule,{"general":"总则","supplement":"补充","vision":config},vision,trace)
            call,=trace["calls"]
            self.assertEqual(ctx.exception.code,"invalid_model_response")
            self.assertEqual(call["validation_field"],"$.weights[0].page_index")
            self.assertEqual(call["validation_code"],"unknown_or_ineligible_source_page")
            diagnostic=(output/call["invalid_response_path"]).read_text()
            self.assertNotIn(plain,diagnostic)
            self.assertNotIn("another-demo",diagnostic)
            self.assertIn("redacted",diagnostic)
            self.assertEqual(complete.call_count,1)

    def test_legend_compatibility_and_unverified_boxes(self):
        from fixtures import matrix_page
        raw=matrix_page()
        raw["tables"][0]["legend"]["present"]={"value":"有记录","bbox":[.1,.1,.2,.2]}
        parsed=normalize(raw,"R050","certificate_pages")
        table=parsed["tables"][0]
        self.assertEqual(table["legend"]["present"],"有记录")
        self.assertEqual(table["legend"]["entry_boxes"]["present"],[.1,.1,.2,.2])
        event={}
        reconcile_page(parsed,b"not an image",event)
        self.assertEqual(event["matrix_localization"][0]["status"],"source_page_only")
        self.assertIsNone(table["cells"][0][0]["bbox"])
        self.assertEqual(table["cells"][0][0]["status"],"present")
