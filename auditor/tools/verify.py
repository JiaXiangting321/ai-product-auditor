"""Rebuild and verify a clean RC2 release against bundled loopback fixtures."""
import argparse
from collections import Counter
import csv
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from mock_gateway import run as mock_run

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from advanced import fact_schema
from protocol.artifact_hash import path_digest
from protocol.contracts import read_rows
from vision import read_json, write_json, write_rows

RULE_SOURCE=ROOT/"src/data/competition-rules.jsonl"
ADVANCED_SOURCE=ROOT/"contest/01_规则包/进阶规则60条.jsonl"
VALIDATORS=ROOT/"contest/02_协议与评分/校验工具"
DEMO_SOURCE=ROOT/"demo/inputs/tasks.jsonl"
MATRIX_SOURCE=ROOT/"coverage/inputs/tasks.jsonl"
BOUNDARY_REFS=ROOT/"coverage/scoring/boundaries.jsonl"
DEMO_REFS=ROOT/"demo/scoring/references.jsonl"
BROWSER_TOOLS=(ROOT/"tools/browser_check.py",ROOT/"tools/product_operations.py")
TRACE_SUFFIX=".trace.jsonl"


def indexed(path,key="audit_unit_id"):
    items=read_rows(path,False)
    result={item[key]:item for item in items}
    assert len(items)==len(result),path
    return result


def file_event_choices(events):
    return dict(Counter(item["source"] for item in events))


def build_ledger(work,matrix_predictions, matrix_traces, events):
    tasks=indexed(MATRIX_SOURCE)
    original=indexed(ADVANCED_SOURCE,"rule_id")
    archived=read_json(ROOT/"coverage/archived-live-status.json")["rules"]
    provenance=read_json(ROOT/"coverage/provenance.json")
    family=provenance["boundaries"]
    coverage=Counter()
    report=[]
    exact={row["audit_unit_id"]:row for row in events if "audit_unit_id" in row}
    for rid in sorted(original):
        units=[u for u,task in tasks.items() if task["rule_id"]==rid]
        sample=tasks[units[0]]
        expected=original[rid]
        assert sample["rule_version"]==expected["version"]=="3.0"
        schema=fact_schema(rid)
        modes="program" if schema or rid=="R050" else "generic_model"
        coverage[modes]+=1
        material_keys=set()
        for uid in units:
            task=tasks[uid]
            pred=matrix_predictions[uid]
            trace=matrix_traces[uid]
            assert pred["execution_status"]=="completed" and trace["execution_status"]=="completed"
            material_keys.update((m["role"] for m in task["materials"]))
            if rid!="R050":
                assert uid in exact
                assert exact[uid]["roles"]==[{k:m[k] for k in ("material_id","role","page_index")} for m in task["materials"]]
            else:
                assert trace["observations"]
            assert pred["evidence"] or pred["applicability"]!="applicable" or trace["call_count"]
        live=archived.get(rid,[])
        tests=[u for u in units if u in family]
        if not tests and modes=="program":
            tests=["R050 列表/矩阵及遮挡回归" if rid=="R050" else "test_advanced_pipeline"]
        report.append(dict(rule_id=rid,rule_version="3.0",title=expected["title"],
             family=expected["rule_family_id"],execution_mode=modes,
             source_path="contest/01_规则包/进阶规则60条.jsonl#"+rid,
             rule_text=expected["rule_text"],materials=" / ".join(sorted(material_keys)),
             fact_schema=schema[0] if schema else "page tables" if rid=="R050" else "审查标签与材料依据 JSON",
             evidence="适用时核对材料 ID、源页、决定性事实与可用区域",
             input_cases=" / ".join(units),cases_completed=len(units),boundary_test=" / ".join(tests),
             quality_scope="接口执行验证" if modes=="generic_model" else "有专用判定与离线回归",
             history_real_http_200=len(live),history_status="archive (pre-RC2)" if live else "待真实验证",
             history_path="coverage/archived-live-status.json#"+rid if live else "",
             historical_manual_review="see archived cases" if any("historical_evidence_review" in row for row in live) else "待核对",
             result_path="matrix/predictions.jsonl#"+units[0],trace_path="matrix/predictions.jsonl.trace.jsonl#"+units[0]))
    with (work/"coverage.csv").open("w",newline="",encoding="utf-8") as stream:
        writer=csv.DictWriter(stream,list(report[0]))
        writer.writeheader()
        writer.writerows(report)
    assert coverage=={"program":19,"generic_model":41}
    return dict(coverage)


def store_f08(demo,out):
    from PIL import Image
    from review_identifier_boxes import pixels
    tasks=indexed(DEMO_SOURCE)
    traces=indexed(demo/"predictions.jsonl.trace.jsonl")
    final=indexed(demo/"predictions.jsonl")
    historical=read_json(ROOT/"demo/f08-original/historical.json")
    records=[]
    out.mkdir()
    for old in historical["rows"]:
        uid,rid=old["audit_unit_id"],old["rule_id"]
        task=tasks[uid]
        materials={(m["material_id"],m["page_index"]):m for m in task["materials"]}
        model=read_json(ROOT/"demo/f08-original"/f"{rid}-response.json")
        raw=json.loads(model["choices"][0]["message"]["content"])
        row=final[uid]
        trace=traces[uid]
        assert row["label"]==old["label"]=="reject" and row["applicability"]=="applicable"
        assert trace["certificate_check"]["facts"]==raw["certificate_facts"]
        if rid=="R043":
            printed=[f for f in raw["certificate_facts"] if f["first_page"]=="yes"]
            assert len(printed)==1 and all(m["page_index"]==1 for m in task["materials"])
            assert len(row["evidence"])==1 and "bbox" not in row["evidence"][0]
            assert row["evidence"][0]["material_id"]==printed[0]["material_id"]
            assert "DOC-99" not in json.dumps(raw)
        else:
            assert task["metadata"]["withdrawal_date"]==task["review_date"]=="2029-07-12"
            assert "2029-12-31" in row["reason"]
        pictures={}
        for stage,references in [("old",old["evidence"]),("rc2",row["evidence"])]:
            for index,proof in enumerate(references,1):
                material=materials[(proof["material_id"],proof["page_index"])]
                with Image.open(DEMO_SOURCE.parent/material["relative_path"]) as original:
                    coords=pixels(proof["bbox"],original.width,original.height) if proof.get("bbox") else None
                    outcome=original.crop(coords) if coords else original
                    name=f"{rid}-{stage}-{index}.png"
                    outcome.save(out/name)
                pictures[name]=proof
        records.append(dict(rule_id=rid,audit_unit_id=uid,raw_facts=raw["certificate_facts"],
             label=row["label"],applicability=row["applicability"],reason=row["reason"],
             task_dates=dict(review_date=task["review_date"],withdrawal_date=task["metadata"].get("withdrawal_date")),
             location=trace["certificate_check"].get("localization",trace.get("identifier_localization")),
             images=pictures))
    write_json(out/"review.json",dict(scope="RC2 archived-response replay",historical=historical,
               visual_review_manual_required=True,records=records))


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,required=True)
    cli.add_argument("--browser",action="store_true")
    cli.add_argument("--product",action="store_true",help="Also runs the Firefox evidence checks")
    args=cli.parse_args()
    work=args.out.resolve()
    work.mkdir(parents=True)
    env={k:v for k,v in os.environ.items() if k.lower() not in
         {"openai_api_key","openai_base_url","audit_reference_pack","http_proxy","https_proxy","all_proxy","no_proxy","pythonpath"}}
    env.update(PYTHONDONTWRITEBYTECODE="1",PYTHONPATH=str(ROOT/"src"),NO_PROXY="127.0.0.1")
    def call(tag,*args):
        cmd=list(map(str,args))
        result=subprocess.run(cmd,env=env,cwd=ROOT,text=True,capture_output=True)
        record="\n".join((" ".join(cmd),result.stdout,result.stderr,f"exit {result.returncode}"))
        clean=record.replace(str(work),"[verification directory]").replace(str(ROOT),"[package]")
        (work/f"{tag}.log").write_text(clean+"\n")
        if result.returncode:
            raise RuntimeError(f"{tag} failed. See {work/f'{tag}.log'}\n{result.stderr}")
        return result.stdout

    def contests(*args):
        return ["bash",ROOT/"run.sh",*args]

    def python(*args):
        return [sys.executable,"-B",*args]

    artifacts=work/"build"
    call("build",*contests("build","--rules",RULE_SOURCE,"--config",ROOT/"src/config.terra.json","--out",artifacts))
    manifest=read_json(artifacts/"artifact_manifest.json")
    assert len(manifest["entries"])==62 and path_digest(artifacts)==path_digest(ROOT/"build")
    assert len(read_json(artifacts/"engine/sop-build-policy.json")["entries"])==2
    from app import Auditor
    version=Auditor(artifacts,None).version

    demo=work/"demo"
    matrix=work/"matrix"
    boundary=work/"boundary"
    for folder in (demo,matrix,boundary):
        folder.mkdir()
    shutil.copyfile(ROOT/"demo/provenance.json",demo/"provenance.json")

    def mock(mapfile,args,tag):
        events=[]
        mock_run(mapfile,args,events)
        write_json(work/f"{tag}.json",events)
        return events

    def infer(infile,mapfile,output,tag):
        return mock(mapfile,["infer","--input",infile,"--artifacts",artifacts,"--out",output],tag)
    phen=demo/"predictions.jsonl"
    all_pred=matrix/"predictions.jsonl"
    demo_events=infer(DEMO_SOURCE,ROOT/"demo/replay.json",phen,"gateway-demo")
    matrix_events=infer(MATRIX_SOURCE,ROOT/"coverage/replay.json",all_pred,"gateway-matrix")
    ann=ROOT/"demo/annotation"
    annotated=demo/"annotations.jsonl"
    anno_events=mock(ROOT/"demo/replay.json",["annotate","--input",ann/"tasks.jsonl","--targets",ann/"targets.jsonl",
                        "--artifacts",artifacts,"--out",annotated],"gateway-annotate")
    matrix_predictions=indexed(all_pred)
    matrix_traces=indexed(matrix/"predictions.jsonl.trace.jsonl")
    demo_predictions=indexed(phen)
    assert len(matrix_predictions)==137 and len(demo_predictions)==18 and len(read_rows(annotated,False))==3
    assert all(p["execution_status"]=="completed" for p in demo_predictions.values())

    for tag,inp,preds in [("demo",DEMO_SOURCE,phen),("matrix",MATRIX_SOURCE,all_pred)]:
        path=work/f"official-{tag}.json"
        call(f"official-{tag}",*python(VALIDATORS/"validate_submission.py","--inputs",inp,
                                      "--predictions",preds,"--out",path))
        state=read_json(path)
        assert not state["issues"] and not state["missing_ids"] and not state["official"]
    annotations=call("official-annotations",*python(VALIDATORS/"validate_annotations.py",
        "--inputs",ann/"tasks.jsonl","--targets",ann/"targets.jsonl","--predictions",annotated))
    write_json(work/"official-annotations.json",json.loads(annotations))

    def score(plugin, inputs, outputs, references, report):
        call(f"{report.parent.name}-{plugin}",*contests("evaluate","--plugin",plugin,"--inputs",inputs,
                 "--outputs",outputs,"--references",references,"--out",report))
        result=read_json(report)
        assert result["call_count"]==1 and not result["errors"]
        return result["metrics"]

    demo_scores=score("conclusion",DEMO_SOURCE,phen,DEMO_REFS,demo/"conclusion.json")
    cites=score("evidence",DEMO_SOURCE,phen,DEMO_REFS,demo/"evidence.json")
    assert demo_scores["all"]==demo_scores["correct"]==18
    boundary_ids=indexed(BOUNDARY_REFS)
    boundary_inputs=boundary/"inputs/tasks.jsonl"
    boundary_preds=boundary/"predictions.jsonl"
    write_rows(boundary_inputs,(task for uid,task in indexed(MATRIX_SOURCE).items() if uid in boundary_ids))
    write_rows(boundary_preds,(p for uid,p in matrix_predictions.items() if uid in boundary_ids))
    shutil.copyfile(BOUNDARY_REFS,boundary/"references.jsonl")
    by_family=read_json(ROOT/"coverage/provenance.json")["boundaries"]
    families={}
    for name,size in (("F07",34),("F08",38)):
        selection={uid for uid,f in by_family.items() if f==name}
        family_dir=boundary/name
        family_dir.mkdir()
        for source,fname in [(boundary_inputs,"inputs.jsonl"),(boundary_preds,"predictions.jsonl"),
                             (BOUNDARY_REFS,"references.jsonl")]:
            write_rows(family_dir/fname,(p for uid,p in indexed(source).items() if uid in selection))
        result=score("conclusion",family_dir/"inputs.jsonl",family_dir/"predictions.jsonl",
            family_dir/"references.jsonl",family_dir/"conclusion.json")
        assert result["all"]==result["correct"]==size
        families[name]={"planned":size,"correct":result["correct"]}
    modes=build_ledger(work,matrix_predictions,matrix_traces,matrix_events)
    resources=dict(paid_api_calls=0,paid_api_usd=0,transport="loopback simulated gateway",
       real_usage=None,demo=file_event_choices(demo_events),annotations=file_event_choices(anno_events),
       execution_matrix=file_event_choices(matrix_events),demo_response_provenance=read_json(demo/"provenance.json")["cases"])
    write_json(demo/"resource-report.json",resources)
    store_f08(demo,work/"f08")
    call("linux-tests",*python("-m","unittest","discover","-s",ROOT/"src/tests","-v"))
    test_log=(work/"linux-tests.log").read_text()
    import re
    test_count=int(re.search(r"Ran ([0-9]+) tests",test_log)[1])
    call("iterate-release",*contests("release-demo","--artifacts",artifacts,"--out",work/"feedback","all"))
    active=read_json(work/"feedback/rehearsal.json")
    if args.browser or args.product:
        call("browser",*python(BROWSER_TOOLS[0],"--artifacts",artifacts,"--run",demo,"--out",work/"browser"))
    operations=None
    if args.product:
        call("product",*python(BROWSER_TOOLS[1],"--artifacts",artifacts,"--work",work,"--out",work/"product"))
        with (work/"product/product-operations.csv").open() as stream:
            results=list(csv.DictReader(stream))
        assert len(results)==16 and all(row["result"]=="通过" for row in results)
        operations=len(results)
    call("rc2-probes",*python(ROOT/"tools/verify_rc2.py",work))
    if args.product:
        from release_ledger import create as create_release_ledger
        create_release_ledger(work)
    summary=dict(candidate="RC3",paid_calls=0,official=False,build_versions=len(manifest["entries"]),
        build_hash=path_digest(artifacts),engine=version,advanced_rules=sum(modes.values()),advanced_execution=modes,
        execution_cases=len(matrix_predictions),demo_cases=len(demo_predictions),planned_annotations=len(read_rows(annotated,False)),
        boundaries=families,test_count=test_count,client_python=sys.version.split()[0],
        pillow=importlib.metadata.version("Pillow"),product_operations=operations,
        browser_clicks=len(read_json(work/"browser/checks.json")) if (work/"browser/checks.json").exists() else None,
        evidence_metrics=cites,archived_live_rule_ids=len(read_json(ROOT/"coverage/archived-live-status.json")["rules"])-1,
        release=active["records"])
    write_json(work/"summary.json",summary)
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
