import json
from copy import deepcopy
import unittest
from advanced import parse_review_message, result_from_response
from annotation_facts import source_pages

MAT = {"material_id":"m-a", "page_index":2, "role":"package_photos"}
TASK = {"materials":[MAT]}
BOX = [.1, .1, .9, .9]
LINE = [.22, .22, .42, .34]


def inventory(name, value, box=LINE):
    return {"coverage":"complete","bbox":BOX,
            "fields":[{"name":name,"value":value,"bbox":box}]}


def decide(rule, **page):
    key = "label_pages" if rule == "R021" else "model_pages"
    payload = {key:[{"material_id":MAT["material_id"],"page_index":2,**page}]}
    original = deepcopy(payload)
    trace = {}
    pred = result_from_response(payload, TASK, {"rule_id":rule,"rule_text":"test"}, trace)
    assert payload == original
    regions = source_pages(TASK, trace)[0][1]["annotation_regions"]
    return pred, trace, regions


class PerFieldTest(unittest.TestCase):
    def test_independent_package_sufficient_when_tag_exclusion_unverified(self):
        unsupported = {"coverage":"ruled_out","bbox":None,"fields":[]}
        pred, trace, regions = decide("R060", package=inventory("型号","AX-13"),tag=unsupported)
        self.assertEqual(pred["label"],"pass")
        self.assertEqual(trace["field_validation"][0]["issue"],"unsupported_carrier_exclusion")
        self.assertEqual([r["value"] for r in regions],["AX-13"])
        self.assertEqual(pred["evidence"][0]["page_index"],2)
        pred,_,_=decide("R060", package=inventory("批次","AX-13"), tag=unsupported)
        self.assertEqual(pred["label"],"ambiguous")

    def test_partial_carrier_preserves_positive_but_cannot_prove_absence(self):
        tag = {"coverage":"complete","bbox":BOX,"fields":[]}
        for key, expected in (("型号","pass"),("批次","ambiguous")):
            carrier = inventory(key,"B-29")
            carrier["fields"].append({"name":"颜色","value":"蓝","bbox":[.7,.7,.99,.99]})
            pred, trace, _ = decide("R060",package=carrier,tag=tag)
            self.assertEqual(pred["label"],expected)
            self.assertEqual(trace["structured_review"]["facts"][0]["package"]["coverage"],"partial")

    def test_identical_print_cannot_establish_carrier(self):
        p=inventory("型号","X-92")
        pred,_,regions=decide("R060",package=p,tag=deepcopy(p))
        self.assertEqual(pred["label"],"ambiguous")
        self.assertEqual(regions,[])
        pred,_,_=decide("R060",package=p,tag=inventory("型号","X-92",[.6,.6,.8,.7]))
        self.assertEqual(pred["label"],"pass")

    def test_explicit_boundary_occlusion_and_separate_records(self):
        a={"status":"readable","value":"X-12","bbox":LINE}
        b={"status":"readable","value":"Q-23","bbox":[.22,.36,.42,.46]}
        label=dict(boundary="clear",bbox=BOX,model=a,number=b)
        weak=dict(label,boundary_obscured=True)
        pred,_,regions=decide("R021",complete=True,bbox=BOX,labels=[weak])
        self.assertEqual(pred["label"],"ambiguous")
        self.assertEqual({r["value"] for r in regions},{"X-12","Q-23"})
        partial=dict(boundary="clear",bbox=BOX,model=a)
        pred,_,_=decide("R021",complete=True,bbox=BOX,labels=[partial,{"number":b}])
        self.assertEqual(pred["label"],"ambiguous")
        pred,_,_=decide("R021",complete=False,bbox=BOX,labels=[partial,label])
        self.assertEqual(pred["label"],"pass")

    def test_missing_inventory_and_wrong_page(self):
        pred,_,_=decide("R021",complete=True,labels=[])
        self.assertEqual(pred["label"],"ambiguous")
        with self.assertRaises(ValueError):
            decide("R021",complete=True,bbox=BOX,labels=[],page_index=7)

    def test_r021_recovered_bbox_never_regroups_fields(self):
        x={"label_pages":[{"material_id":"m-a","page_index":2,"complete":True,"bbox":BOX,
                           "labels":[{"boundary":"clear","bbox":BOX,"model":{"status":"readable","value":"K","bbox":LINE}},
                                     {"number":{"status":"missing","value":None,"bbox":None}}]}]}
        text=json.dumps(x,separators=(",",":")).replace('0.42,0.34]}','0.42,0.34}')
        event={}
        parsed=parse_review_message(text,dict(TASK,rule_id="R021"),event)
        self.assertEqual(parsed,x)
        self.assertEqual(len(event["json_recovery"]["edits"]),1)
        decision=result_from_response(parsed,TASK,{"rule_id":"R021","rule_text":"test"},{})
        self.assertEqual(decision["label"],"ambiguous")
