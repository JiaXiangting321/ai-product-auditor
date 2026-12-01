"""Maintain independent local examples for the conclusion and citation plugins."""
from pathlib import Path
import json

ROOT=Path(__file__).resolve().parents[1]
EXPECTED={
 "u14129f61":"pass", "u17f44a82":"pass", "u4681920a":"pass", "udb77849a":"pass",
 "ud44e8c59":"pass", "uee70b6bb":"ambiguous", "u12dda2fb":"reject","u5c3f0760":"reject",
 "fixture-0":"pass","uac91f4ce":"pass","u6e21a722":"reject","u68bac81b":"reject","u46f4eef4":"ambiguous",
 "uf5ae3e50":"reject","u463143f5":"pass","uacad3509":"reject","uf2a3e6a3":"ambiguous","ud5b9c34d":"reject",
}
def main():
    with (ROOT/"demo/scoring/references.jsonl").open("w") as out:
        for line in (ROOT/"demo/inputs/tasks.jsonl").read_text().splitlines():
            t=json.loads(line)
            fields={k:t[k] for k in ("audit_unit_id","rule_id","rule_version")}
            uid=t["audit_unit_id"]
            fields.update(label=EXPECTED[uid[:9]],applicability="applicable")
            if t["rule_id"]=="R041":
                fields["evidence"]=[
                    dict(material_id="md3d4e23c8e67dd4ad1441c751bd28b83",page_index=1,
                         visible_facts=[dict(readable=True,text="正面标称重量 742.5 g",bbox=[.11,.22,.47,.28])]),
                    dict(material_id="m1b6c1f3622616109dcc0f7987ff90e25",page_index=1,
                         visible_facts=[dict(readable=True,text="背面标称重量 750 g",bbox=[.11,.22,.47,.28])])
                ]
            if t["rule_id"]=="R048":
                material,=t["materials"]
                fields["evidence"]=[dict(material_id=material["material_id"],page_index=material["page_index"],
                    visible_facts=[
                        dict(readable=True,text="签发日：2029-01-01",bbox=[.095,.200,.290,.236]),
                        dict(readable=True,text="有效起始日：2029-01-01",bbox=[.095,.272,.328,.308]),
                        dict(readable=True,text="有效截止日：2029-12-31",bbox=[.095,.342,.328,.378])])]
            out.write(json.dumps(fields,ensure_ascii=False)+"\n")
if __name__=="__main__":
    main()
