from pathlib import Path
import unittest

from annotation_facts import region_answers,source_pages
from app import ROOT,load_tasks,scoped_dependencies
from decisions import clean
from evaluation_plugins import execute,registry
from iteration import evaluate_proposal
from vision import read_json


class Rc2RegressionTest(unittest.TestCase):
    def test_r042_prompt_is_specific_and_normalizer_is_shared(self):
        self.assertIn("rule_prompts/R042.txt",scoped_dependencies("R042"))
        self.assertNotIn("rule_prompts/R042.txt",scoped_dependencies("R050"))
        for ruleid in ("B001","R042","R050","R059"):
            self.assertIn("decisions.py",scoped_dependencies(ruleid))

    def test_multilingual_annotations_use_source_and_actual_line(self):
        row=lambda mid,idx,lines: dict(material_id=mid,page_index=idx,lines=lines)
        task={"materials":[{"material_id":"page-1","page_index":1}]}
        box=[.1,.1,.5,.2]
        trace={"structured_review":{"schema":"text_pages","facts":[
            row("page-1",1,[{"text":"保持直立","bbox":box},{"text":"Keep upright","bbox":box}]),
            row("other-page",1,[{"text":"无关","bbox":box}])
        ]}}
        _,page=source_pages(task,trace)[0]
        answers=list(region_answers("提取中文提示语，不包含字段名",page["annotation_regions"],clean))
        self.assertEqual(answers,[("保持直立","value",box)])
        self.assertEqual(list(region_answers("提取英文提示语",page["annotation_regions"],clean)),
                         [("Keep upright","value",box)])
        self.assertFalse(list(region_answers("提取产品编号",page["annotation_regions"],clean)))

    def test_plain_feedback_requires_authority_or_evidence(self):
        rule={"rule_id":"R060","version":"3.0","rule_text":"本规则未定义“较小”的尺寸范围。"}
        item={"teacher_proposal":"建议把较小设为 80 mm"}
        self.assertEqual(evaluate_proposal(item,{},rule,Path("."))["decision"],"reject")
        item={"teacher_proposal":"不要把较小设为 80 mm"}
        self.assertEqual(evaluate_proposal(item,{},rule,Path("."))["decision"],"defer")

    def test_external_worker_mutation_is_reported_and_input_stays(self):
        specs=registry(ROOT.parent/"tools/plugin_examples/registry.json")
        payload=dict(inputs=[{"metadata":{}}],outputs=[1],references=[2],context={"schema_version":"1.3.1"})
        mutated=execute("fixture-mutation",payload,4,specs["fixture-mutation"])
        self.assertEqual(mutated["errors"][0]["code"],"plugin_input_mutation")
        self.assertEqual(payload["inputs"],[{"metadata":{}}])
        healthy=execute("local-fixture",payload,4,specs["local-fixture"])
        self.assertEqual(healthy["plugin_version"],"2.1")
        self.assertEqual(healthy["metrics"],{"tasks":1,"predictions":1,"references":1})
