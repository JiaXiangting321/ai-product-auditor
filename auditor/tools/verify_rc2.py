"""Paired regression probes for the six audited RC1 shortcomings."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from mock_gateway import gateway, run as mock_run

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from protocol.artifact_hash import path_digest
from protocol.contracts import bbox_ok,read_rows
from vision import read_json,write_json,write_rows


def check(verify):
    work=verify/"rc2-probes"
    work.mkdir()
    env={k:v for k,v in os.environ.items() if k.lower() not in
         {"openai_api_key","openai_base_url","audit_reference_pack","http_proxy","https_proxy","all_proxy","no_proxy","pythonpath"}}
    env.update(PYTHONDONTWRITEBYTECODE="1",NO_PROXY="127.0.0.1")
    def run(tag,*args,environment=env,cwd=ROOT):
        cmd=[str(a) for a in args]
        p=subprocess.run(cmd,cwd=cwd,env=environment,capture_output=True,text=True,check=False)
        text="\n".join([" ".join(cmd),p.stdout,p.stderr,f"exit {p.returncode}"]).replace(str(verify),"[verification]").replace(str(ROOT),"[package]")
        (work/f"{tag}.log").write_text(text+"\n")
        if p.returncode:
            raise RuntimeError(f"{tag} failed: {p.stderr}")
        return p.stdout
    def invoke(tag,*args,environment=env):
        return run(tag,"bash",ROOT/"run.sh",*args,environment=environment)

    rows=read_rows(ROOT/"demo/inputs/tasks.jsonl",False)
    b001=next(t for t in rows if t["audit_unit_id"]=="u463143f504a9b3bb8fb5fb712fd216b5")
    r035=next(t for t in rows if t["rule_id"]=="R035")
    tests=work/"input"
    shutil.copytree(ROOT/"demo/inputs/assets",tests/"assets")
    cases=[b001,dict(b001,rule_version="3.1",audit_unit_id="same-page-v31"),
           dict(b001,audit_unit_id="same-page-repeat-v30"),dict(b001,rule_version="3.1",audit_unit_id="same-page-repeat-v31")]
    single=tests/"single.jsonl"
    versions=tests/"version.jsonl"
    write_rows(single,[b001])
    write_rows(versions,cases)
    artifact=verify/"build"
    replay=ROOT/"demo/replay.json"
    events=[]
    def infer(tag,tasks,environment,dir_name):
        target=work/dir_name/"predictions.jsonl"
        invoke(tag,"infer","--input",tasks,"--artifacts",artifact,"--out",target,environment=environment)
        return read_rows(target,False),read_rows(target.with_suffix(".jsonl.trace.jsonl"),False)

    missing_base,m0=infer("missing-base",single,env,"missing-base")
    with gateway(replay,events) as local:
        no_key={k:v for k,v in local.items() if k!="OPENAI_API_KEY"}
        missing_key,m1=infer("missing-key",single,no_key,"missing-key")
        pred,traces=infer("same-images-versions",versions,local,"versions")
        warm_output=work/"versions/probe-no-key.jsonl"
        invoke("warm-cache-without-key","infer","--input",single,"--artifacts",artifact,
               "--out",warm_output,environment=no_key)
        warm_no_key=read_rows(warm_output,False)
        warm_trace=read_rows(warm_output.with_suffix(".jsonl.trace.jsonl"),False)
        assert warm_no_key[0]["error_code"]=="api_key_missing" and warm_trace[0]["call_count"]==0
    assert missing_base[0]["error_code"]=="gateway_not_configured" and m0[0]["call_count"]==0
    assert missing_key[0]["error_code"]=="api_key_missing" and m1[0]["call_count"]==0
    assert len(events)==4 and all("error" not in item for item in events)
    assert [t["call_count"] for t in traces]==[2,2,0,0]
    assert [p["label"] for p in pred]==["pass","reject","pass","reject"]
    def pages(t,field):
        return {x["image_sha256"]:x[field] for x in t["calls"]}
    assert pages(traces[0],"cache_key").keys()==pages(traces[1],"cache_key").keys()
    assert set(pages(traces[0],"cache_key").values()).isdisjoint(pages(traces[1],"cache_key").values())
    assert pages(traces[0],"cache_key")==pages(traces[2],"cache_key")
    assert pages(traces[1],"cache_key")==pages(traces[3],"cache_key")
    write_json(work/"gateway-cache.json",{"base_and_key_required":True,"unconfigured":missing_base[0]["error_code"],
             "missing_key":missing_key[0]["error_code"],"unconfigured_requests":0,"missing_key_requests":0,
             "mock_requests":len(events),"traces":traces,"labels":[p["label"] for p in pred],"paid_api_calls":0})
    policy=read_json(artifact/"engine/policy.json")
    sop=read_json(artifact/"engine/sop-build-policy.json")["entries"]
    assert [t["rule_parameters"]["threshold_mm"] for t in traces]==[100,80,100,80]
    for entry in sop:
        rule=policy["rules"]["B001@"+entry["rule_version"]]
        assert entry["source_quotes"][0].startswith("在练习市场 Q")
        assert all(quote in rule["rule_text"] for quote in entry["source_quotes"])
        assert sha256(rule["rule_text"].encode()).hexdigest()==entry["artifact"]["source_hash"]
        assert "全部" in "".join(entry["sop"]["label_conditions"]["pass"]) or "所有业务要求" in "".join(entry["sop"]["label_conditions"]["pass"])
        assert "最长边" in str(entry["sop"]["clarifications"]) and "持平允许" in entry["build_policy"]["quality_gates"]["repair"]
    write_json(work/"b001-rule-versions.json",{"thresholds":[100,80],"sop":sop,"labels":[p["label"] for p in pred]})

    isolated=work/"dependency-source"
    shutil.copytree(ROOT/"src",isolated,ignore=shutil.ignore_patterns("__pycache__"))
    registry=work/"dependency-registry"
    def reg(tag,*args):
        return json.loads(run(tag,sys.executable,"-B",isolated/"registry.py","--root",registry,*args,cwd=isolated))
    reg("registry-import","import","--rules",isolated/"data/competition-rules.jsonl")
    def build(tag):
        return reg(tag,"build","--config",isolated/"config.terra.json")
    def jobs(tag):
        data=reg(tag,"status")
        state={j["id"]:j for j in data["jobs"]}
        return {rule:dict(id=key,build_sha256=state[key]["sha256"],engine=state[key]["artifact_version"],
                dependencies=state[key]["dependencies"]) for rule,key in data["latest_build"].items()}
    initial=build("dependencies-initial")
    old=jobs("dependencies-old-jobs")
    fragment=isolated/"rule_prompts/R042.txt"
    fragment.write_text(fragment.read_text().replace("抄录原生产日","转录原生产日"))
    selective=build("dependencies-selective")
    new=jobs("dependencies-new-jobs")
    changed=[k for k in sorted(new) if new[k]!=old[k]]
    assert initial=={"built":62,"reused":0,"failed":0} and selective=={"built":1,"reused":61,"failed":0}
    assert changed==["R042@3.0"] and old["R050@3.0"]==new["R050@3.0"]
    assert old["R042@3.0"]["engine"]!=new["R042@3.0"]["engine"]
    decisions=isolated/"decisions.py"
    source=decisions.read_text()
    old_body='return unicodedata.normalize("NFKC", value).strip() if isinstance(value, str) else ""'
    assert old_body in source
    decisions.write_text(source.replace(old_body,'if not isinstance(value, str):\n        return ""\n    return unicodedata.normalize("NFKC", value).strip()'))
    shared=build("dependencies-shared")
    newer=jobs("dependencies-shared-jobs")
    impacted=[k for k in sorted(newer) if new[k]!=newer[k]]
    assert shared=={"built":62,"reused":0,"failed":0} and set(impacted)==set(old)
    write_json(work/"incremental.json",{"local_change":"rule_prompts/R042.txt","result":selective,"changed":changed,
               "shared_change":"decisions.py: equivalent implementation of shared clean()","shared_result":shared,
               "shared_changed":impacted,"old":old,"local_after":new,"shared_after":newer})

    r035_tasks=tests/"r035.jsonl"
    write_rows(r035_tasks,[r035])
    ann=work/"r035/annotations.jsonl"
    r035_events=[]
    mock_run(replay,["annotate","--input",r035_tasks,"--targets",ROOT/"demo/annotation/r035-target.jsonl",
            "--artifacts",artifact,"--out",ann],r035_events)
    target,=read_rows(ROOT/"demo/annotation/r035-target.jsonl",False)
    row,=read_rows(ann,False)
    assert len(r035_events)==1 and all(row[field]==target[field] for field in ("annotation_id","material_id","page_index","audit_unit_id"))
    assert (row["value"],row["status"],row["label"])==("保持干燥","value","pass") and bbox_ok(row["bbox"])
    from PIL import Image
    from review_identifier_boxes import pixels
    material,=[m for m in r035["materials"] if m["material_id"]==row["material_id"]]
    with Image.open(tests/material["relative_path"]) as original:
        original.crop(pixels(row["bbox"],original.width,original.height)).save(work/"r035/crop.png")
    write_json(work/"r035/result.json",{"output":row,"mock_requests":len(r035_events),
             "source_sha256":r035_events[0]["image_sha256"][0],"source":"archived genuine response replay"})

    isolated_plugins=work/"external-plugins"
    shutil.copytree(ROOT/"tools/plugin_examples",isolated_plugins)
    paths={"inputs":ROOT/"demo/inputs/tasks.jsonl","outputs":verify/"demo/predictions.jsonl",
           "references":ROOT/"demo/scoring/references.jsonl"}
    monitored=[*paths.values(),ROOT/"run.sh",ROOT/"src/app.py",ROOT/"src/advanced.py",ROOT/"src/vision.py"]
    before={p.name:path_digest(p) for p in monitored}
    pairs=[item for k,v in paths.items() for item in ("--"+k,v)]
    external=work/"plugin-reports.json"
    conf=work/"external-disable.json"
    write_json(conf,{"local-fixture":False})
    invoke("plugin-external","evaluate","--plugin","all","--registry",isolated_plugins/"registry.json",
           *pairs,"--timeout",1.3,"--out",external)
    disabled=work/"plugin-disabled.json"
    invoke("plugin-disabled","evaluate","--plugin","local-fixture","--registry",isolated_plugins/"registry.json",
           *pairs,"--config",conf,"--out",disabled)
    results=read_json(external)
    assert results["local-fixture"]["plugin_version"]=="2.1" and results["local-fixture"]["metrics"]["tasks"]==18
    for key,code in [("failure","plugin_failed"),("timeout","plugin_timeout"),("mutation","plugin_input_mutation")]:
        assert results[f"fixture-{key}"]["errors"][0]["code"]==code
    assert not results["conclusion"]["errors"] and not results["evidence"]["errors"]
    assert results["conclusion"]["metrics"]==read_json(verify/"demo/conclusion.json")["metrics"]
    assert read_json(disabled)["call_count"]==0
    assert before=={p.name:path_digest(p) for p in monitored}
    write_json(work/"plugin-integrity.json",{"hashes_before_and_after":before,
                                             "external_registry":True,"all_inputs_unchanged":True})
    checks_gate(work,verify,artifact,invoke)
    multi_version_compare(work,invoke)


def checks_gate(work,verify,artifact,invoke):
    demo=verify/"feedback"
    sources=[t for t in read_rows(ROOT/"demo/inputs/tasks.jsonl",False) if t["rule_id"] in {"R060","R042"}]
    r060=next(t for t in sources if t["rule_id"]=="R060")
    r042=next(t for t in sources if t["rule_id"]=="R042")
    plain=[
        dict(packet_id="plain-threshold",audit_unit_id=r060["audit_unit_id"],
             teacher_proposal="建议给较小练习盒添加 80 mm 阈值。",teacher_source="作者自建反馈对照"),
        dict(packet_id="plain-open",audit_unit_id=r042["audit_unit_id"],
             teacher_proposal="建议直接通过。",teacher_source="作者自建缺见证对照")
    ]
    packet=work/"plain-feedback.json"
    write_json(packet,dict(schema_version="1.3.1",feedback_id="rc2-equal-gate",base_artifact_sha256=path_digest(artifact),items=plain))
    cand=work/"tie-candidate"
    invoke("plain-iterate","iterate","--base",artifact,"--input",ROOT/"demo/inputs/tasks.jsonl","--feedback",packet,"--out",cand)
    report=read_json(cand/"iteration_report.json")
    assert report["action"]=="no_change" and [d["decision"] for d in report["decisions"]]==["reject","defer"]
    for scope in ("repair","protected"):
        folder=work/f"tie-{scope}"
        shutil.copytree(demo/scope,folder,ignore=shutil.ignore_patterns("*.trace.jsonl","vision-cache"))
        for name, artifact_root in (("baseline",artifact),("candidate",cand)):
            mock_run(ROOT/"coverage/replay.json",["infer","--input",folder/"inputs.jsonl","--artifacts",artifact_root,
                      "--out",folder/f"{name}.jsonl"],[])
    gate=work/"equal-gate.json"
    invoke("gate-equal","gate","--baseline",artifact,"--candidate",cand,
           "--repair",work/"tie-repair","--protected",work/"tie-protected","--out",gate)
    report=read_json(gate)
    assert report["promotion_eligible"] and report["sets"]["repair"]["baseline"]["accuracy"]==report["sets"]["repair"]["candidate"]["accuracy"]==1
    state=work/"tie-state.json"
    invoke("equal-init","release","--state",state,"init","--baseline",artifact)
    invoke("equal-acceptance","release","--state",state,"activate","--candidate",cand,"--receipt",gate)
    assert Path(read_json(state)["active"]["path"])==cand
    invoke("equal-rollback","release","--state",state,"rollback")
    assert Path(read_json(state)["active"]["path"])==artifact
    write_json(work/"tie-rehearsal.json",{"activated":True,"rolled_back":True,"candidate_parent":path_digest(artifact),
               "gate_file":"equal-gate.json","teacher_decisions":["reject","defer"]})


def multi_version_compare(work,invoke):
    def group(key,completed):
        return {"outcomes":{f"{key}-{i}":"pass" for i in range(4)},"correct_ids":[f"{key}-{i}" for i in completed]}
    k0,k1="B001@3.0","B001@3.1"
    old=work/"compare-before.json"
    new=work/"compare-after.json"
    output=work/"multi-version-compare.json"
    write_json(old,{"groups":{k0:group(k0,[0,1]),k1:group(k1,[2,3])}})
    write_json(new,{"groups":{k0:group(k0,[0,2]),k1:group(k1,[1,3])}})
    invoke("multi-version","compare","--baseline",old,"--candidate",new,"--out",output)
    result=read_json(output)
    assert result[k0]==dict(fixed=[k0+"-2"],regressions=[k0+"-1"],unchanged_correct=[k0+"-0"],unchanged_incorrect=[k0+"-3"])
    assert result[k1]==dict(fixed=[k1+"-1"],regressions=[k1+"-2"],unchanged_correct=[k1+"-3"],unchanged_incorrect=[k1+"-0"])


if __name__=="__main__":
    check(Path(sys.argv[1]).resolve())
