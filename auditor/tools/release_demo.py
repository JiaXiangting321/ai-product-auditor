"""Replay a three-item feedback package against a reversible, deliberately flawed baseline."""
import argparse
import json
import os
from pathlib import Path
from mock_gateway import run as mock_run

ROOT=Path(__file__).resolve().parents[1]
import shutil
import subprocess
import sys


def read(path):
    return json.loads(path.read_text())


def indexed(path):
    return {r["audit_unit_id"]:r for l in path.read_text().splitlines() if (r:=json.loads(l))}


def stage(destination,selections):
    destination.mkdir()
    tasks,answers={},{}
    for folder,ids in selections:
        available=indexed(folder/"tasks.jsonl")
        replies=read((ROOT/"demo/replay.json") if folder==ROOT/"demo/inputs" else ROOT/"coverage/replay.json")["advanced"]
        for uid in ids:
            task=available[uid]
            tasks[uid]=task
            answers[uid]=replies[uid]
            for m in task["materials"]:
                src=folder/m["relative_path"]
                dst=destination/m["relative_path"]
                dst.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(src,dst)
    (destination/"inputs.jsonl").write_text("".join(json.dumps(t,ensure_ascii=False)+"\n" for t in tasks.values()))
    return tasks,answers


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out",type=Path,required=True)
    cli.add_argument("--artifacts",type=Path,default=ROOT/"build")
    cli.add_argument("step",choices=("all","prepare","status","activate","rollback","check"),nargs="?",default="all")
    args=cli.parse_args()
    src,artifacts,out=ROOT/"src",args.artifacts.resolve(),args.out.resolve()
    if args.step in {"all","prepare"}:
        out.mkdir(parents=True)
    sys.path.insert(0,str(src))
    from iteration import bind_engine
    from protocol.artifact_hash import path_digest
    from vision import write_json

    log=out/"commands.log"
    env={k:v for k,v in os.environ.items() if k not in ("OPENAI_API_KEY","OPENAI_BASE_URL")}

    def call(script,*argv,ok=True):
        entry={"iteration.py":"iterate","evaluate_gate.py":"gate","releases.py":"release"}.get(script)
        prefix=["bash",str(ROOT/"run.sh"),entry] if entry else [sys.executable,"-B",str(src/script)]
        cmd=[*prefix,*map(str,argv)]
        result=subprocess.run(cmd,env=env,text=True,capture_output=True)
        with log.open("a") as f:
            f.write(json.dumps(cmd,ensure_ascii=False)+"\n"+result.stdout+result.stderr+f"exit {result.returncode}\n")
        if (result.returncode==0)!=ok:
            raise ValueError(f"Unexpected result calling {script}: {result.stderr}")
        return result.stdout.strip(),result.stderr.strip()

    state=out/"release-state.json"
    base_args=("releases.py","--state",state)
    records=[]
    def running(action,expected=None):
        current,_=call(*base_args,"current")
        if expected is not None:
            assert Path(current)==expected
        actual=out/f"loaded-{action}.jsonl"
        events=[]
        mock_run(ROOT/"coverage/replay.json",["infer","--input",out/"repair/inputs.jsonl",
                 "--artifacts",current,"--out",actual],events)
        row,=indexed(actual).values()
        record=read(state)["active"]
        engine="sha256:"+path_digest(Path(current)/"engine")
        assert row["artifact_version"]==engine and row["execution_status"]=="completed"
        assert record["sha256"]==path_digest(current) and record["source_sha256"]==path_digest(src)
        value=dict(action=action,build_hash=record["sha256"],loaded_engine=engine,
                   runtime_hash=record["source_sha256"],label=row["label"],output=actual.name,
                   paid_calls=0)
        records.append(value)
        write_json(out/f"loaded-{action}.json",value)
        print(json.dumps(value,ensure_ascii=False))
    if args.step=="status":
        print(read(state)["active"]["sha256"])
        return
    if args.step=="activate":
        call(*base_args,"activate","--candidate",out/"candidate","--receipt",out/"gate-positive.json","--source",src)
        running("activated",out/"candidate")
        return
    if args.step=="rollback":
        call(*base_args,"rollback")
        running("rolled_back",out/"baseline")
        return
    if args.step=="check":
        running("check")
        return

    def mutate(base, dest, rule, name, value):
        shutil.copytree(base,dest)
        policy=read(dest/"engine/policy.json")
        rule_policy=policy["rules"][rule+"@3.0"]["numeric_policy"]
        assert rule_policy[name]!=value
        before=rule_policy[name]
        rule_policy[name]=value
        write_json(dest/"engine/policy.json",policy)
        bind_engine(dest)
        return {"rule_id":rule,"parameter":name,"before":before,"after":value}

    inputs=ROOT/"coverage/inputs"
    focus=ROOT/"demo/inputs"
    r060,=[r["audit_unit_id"] for r in indexed(focus/"tasks.jsonl").values() if r["rule_id"]=="R060"]
    boundary="fixture-042-day-30"
    partial="fixture-039-partial-unknown"
    groups={"repair":[boundary],"protected":["fixture-039-lower","fixture-038-mixed"]}
    originals=indexed(ROOT/"coverage/scoring/boundaries.jsonl")
    base=out/"baseline"
    seeded=mutate(artifacts,base,"R042","end_inclusive",False)
    feedback_inputs, bound=stage(out/"feedback-input",[(inputs,[boundary,partial]),(focus,[r060])])
    def material_hashes(uid):
        return {m["material_id"]:h for m,h in zip(feedback_inputs[uid]["materials"],
                                                 bound[uid]["image_sha256"],strict=True)}
    packet=dict(schema_version="1.3.1",feedback_id="local-f07-review",base_artifact_sha256=path_digest(base),items=[
        dict(packet_id="review-calendar",audit_unit_id=boundary,teacher_source="本地独立复核／F07 合成包装",
             teacher_proposal="生产日加 30 个自然日包含第 30 天，应把末端恢复为闭区间。",
             intent=dict(kind="restore_rule_parameter",parameter="end_inclusive",proposed_value=True,
                         rule_quote="不晚于生产日加 30 个自然日",
                         witness=dict(facts=bound[boundary]["response"],image_sha256_by_material=material_hashes(boundary),
                                      observed_label_and_applicability=["reject","applicable"]))),
        dict(packet_id="review-size",audit_unit_id=r060,teacher_source="本地反馈／未经授权的阈值建议",
             teacher_proposal="给较小练习盒补一个 80 mm 阈值。",
             intent=dict(kind="introduce_numeric_threshold",term="较小",unit="mm",value=80)),
        dict(packet_id="review-partial",audit_unit_id=partial,teacher_source="本地反馈／上端点复核",
             teacher_proposal="将该可调高度范围直接判通过，当前只给出可读下端点，尚没有上端点照片。",
             intent=dict(kind="request_decision",decision="pass",
                         witness=dict(facts=bound[partial]["response"],image_sha256_by_material=material_hashes(partial))))
    ])
    for item in packet["items"]:
        item["teacher_proposal"]=json.dumps({"text":item["teacher_proposal"],"intent":item.pop("intent")},ensure_ascii=False)
    write_json(out/"feedback.json",packet)
    good=out/"candidate"
    call("iteration.py","--base",base,"--feedback",out/"feedback.json","--input",out/"feedback-input/inputs.jsonl","--out",good)
    report=read(good/"iteration_report.json")
    assert [x["decision"] for x in report["decisions"]]==["accept","reject","defer"]
    assert "剩余端点" in report["decisions"][2]["reason"]
    assert report["base_artifact_sha256"]==path_digest(base)
    before=read(base/"engine/policy.json")
    after=read(good/"engine/policy.json")
    affected=[key for key in before["rules"] if before["rules"][key]!=after["rules"][key]]
    assert affected==["R042@3.0"]
    assert before["rules"]["R060@3.0"]==after["rules"]["R060@3.0"]
    assert after["rules"]["R042@3.0"]["numeric_policy"]["end_inclusive"] is True
    bad=out/"negative-control-candidate"
    harmful=mutate(good,bad,"R039","endpoints_inclusive",False)
    altered=read(bad/"iteration_report.json")
    altered.update(action="intentional_regression_control",candidate_engine="sha256:"+path_digest(bad/"engine"),
                   negative_control_change=harmful)
    write_json(bad/"iteration_report.json",altered)
    for name,ids in groups.items():
        group=out/name
        _,answers=stage(group,[(inputs,ids)])
        write_json(group/"responses.json",answers)
        (group/"references.jsonl").write_text("".join(json.dumps(originals[uid],ensure_ascii=False)+"\n" for uid in ids))
        for stage_name,artifact in (("baseline",base),("candidate",good),("negative",bad)):
            mock_run(ROOT/"coverage/replay.json",["infer","--input",group/"inputs.jsonl","--artifacts",artifact,
                     "--out",group/f"{stage_name}.jsonl"],[])
    negative=out/"negative-set"
    negative.mkdir()
    for name in groups:
        dst=negative/name
        dst.mkdir()
        for filename in ("inputs","references","baseline","negative"):
            shutil.copyfile(out/name/f"{filename}.jsonl",dst/("candidate.jsonl" if filename=="negative" else f"{filename}.jsonl"))
    for variant,candidate,root in (("positive",good,out),("negative",bad,negative)):
        call("evaluate_gate.py","--baseline",base,"--candidate",candidate,"--repair",root/"repair",
             "--protected",root/"protected","--out",out/f"gate-{variant}.json")
    accepted=read(out/"gate-positive.json")
    refused=read(out/"gate-negative.json")
    assert accepted["promotion_eligible"] and not refused["promotion_eligible"]
    assert accepted["sets"]["repair"]["baseline"]["correct"]==0 and accepted["sets"]["repair"]["candidate"]["correct"]==1
    assert refused["sets"]["protected"]["new_error_ids"]==["fixture-039-lower"]

    call(*base_args,"init","--baseline",base,"--source",src)
    running("baseline",base)
    if args.step=="prepare":
        return
    call(*base_args,"activate","--candidate",good,"--receipt",out/"gate-positive.json","--source",src)
    running("activated",good)
    call(*base_args,"rollback")
    running("rolled_back",base)
    _,denial=call(*base_args,"activate","--candidate",bad,"--receipt",out/"gate-negative.json","--source",src,ok=False)
    assert "did not pass the protection gate" in denial
    running("negative_candidate_refused",base)
    write_json(out/"rehearsal.json",dict(paid_calls=0,baseline_defect=seeded,
        applied_rules=affected,negative_control=harmful,records=records))
    assert [r["label"] for r in records] == ["reject","pass","reject","reject"]
    print("accept / reject / defer, repair 0→1, protection regression denied, rollback engine verified")


if __name__=="__main__":
    main()
