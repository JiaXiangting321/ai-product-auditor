from copy import deepcopy
import unittest

from evaluation_plugins import conclusion, evidence


class PluginVectors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks,cls.refs,cls.preds=[],[],[]
        box=[.1,.1,.5,.5]
        for index in range(64):
            key=dict(audit_unit_id=f"fixture-{index}",rule_id="R050",rule_version="3.0")
            material=dict(material_id="test-page",page_index=1,role="certificate_pages",
                          relative_path="test.png",media_type="image/png")
            cls.tasks.append(dict(key,sample_id=f"sample-{index}",review_date="2029-01-01",
                                  metadata={},materials=[material]))
            label="ambiguous" if index>=52 else "pass"
            cls.refs.append(dict(key,label=label,applicability="applicable",
                                 evidence=[dict(material_id="test-page",page_index=1,
                                      visible_facts=[dict(readable=True,text="A → EDU-753",bbox=box)])]))
            cls.preds.append(dict(key,label=label,applicability="applicable",execution_status="completed",
               trace_id=f"trace-{index}",artifact_version="local-v1",latency_ms=0,cost_units=None,
               reason_code="fixture",reason="A → EDU-753",
               evidence=[dict(material_id="test-page",page_index=1,fact="A → EDU-753",bbox=box)]))

    def test_standard_ratios_and_adversarial_outputs(self):
        base = self.preds[0]
        task = next(t for t in self.tasks if t["audit_unit_id"] == base["audit_unit_id"])
        tasks, preds, refs = [], [], []
        for i in range(10):
            uid = f"score-{i}"
            tasks.append(dict(task,audit_unit_id=uid))
            preds.append(dict(base,audit_unit_id=uid,label="pass" if i<6 else "ambiguous"))
            refs.append(dict(audit_unit_id=uid,rule_id=task["rule_id"],rule_version=task["rule_version"],
                             applicability="applicable",label="pass" if i<5 else "ambiguous" if i==6 else "reject"))
        score = conclusion(tasks,preds,refs,{})["metrics"]
        for k,v in dict(accuracy=.6,machine_review_rate=.6,machine_accuracy=5/6).items():
            self.assertAlmostEqual(score[k],v)
        ambiguous = [dict(p,label="ambiguous",applicability="applicable",reason_code="model_review") for p in self.preds]
        vectors = [(ambiguous,dict(all=64,correct=12,quality=.13125,invalid=0)),
                   ([],dict(missing=64,all=64,accuracy=0)),
                   (self.preds+[base],dict(invalid=1,all=64)),
                   ([dict(base,rule_version="99")]+self.preds[1:],dict(invalid=1)),
                   ([dict(base,label="bad")]+self.preds[1:],dict(invalid=1)),
                   ([dict(base,label=None,execution_status="error",error_code="fixture")]+self.preds[1:],dict(error=1)),
                   (self.preds+[dict(base,audit_unit_id="extra")],dict(extraneous=1,all=64))]
        for outputs,expected in vectors:
            result = conclusion(self.tasks,outputs,self.refs,{})["metrics"]
            for key,val in expected.items():
                self.assertAlmostEqual(result[key],val)

    def test_semantic_support_and_reference_errors(self):
        for change,issue in (({"material_id":"other"},"evidence_material_page_not_in_input"),
                              ({"bbox":[1,0,0,1]},"invalid_bbox"),({"fact":"unrelated text"},None)):
            pred = deepcopy(self.preds[0])
            pred["evidence"][0].update(change)
            detail = evidence(self.tasks,[pred],self.refs,{})["diagnostics"][0]
            if issue:
                self.assertIn(issue,detail["issues"])
            else:
                self.assertEqual(detail["support"],"needs_review")
