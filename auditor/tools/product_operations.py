"""Exercise the existing product CLI, evidence-page clicks, and persistent state."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.request import Request, urlopen

from browser_check import connect, port, stop, wait


def load(path):
    return json.loads(path.read_text())


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    for k in ("artifacts","work","out"):
        cli.add_argument("--"+k,required=True,type=Path)
    a=cli.parse_args()
    root=Path(__file__).resolve().parents[1]
    src=root/"src"
    build,work,out=(getattr(a,k).resolve() for k in ("artifacts","work","out"))
    out.mkdir(parents=True)
    env={k:v for k,v in os.environ.items() if k not in ("OPENAI_API_KEY","OPENAI_BASE_URL")}
    operations={}
    log=out/"commands.log"
    sys.path.insert(0,str(src))
    from protocol.artifact_hash import path_digest
    from app import Auditor

    def record(id, entry, action, expected, actual, path, modality="CLI 实操"):
        operations[id]=dict(id=f"P-TASK-{id:02}",entry=entry,action=action,expected=expected,
                            actual=actual,evidence=path,result="通过",method=modality)

    def invoke(script,*args):
        argv=[sys.executable,"-B",str(src/script),*map(str,args)]
        proc=subprocess.run(argv,env=env,text=True,capture_output=True)
        with log.open("a") as stream:
            stream.write(json.dumps(argv,ensure_ascii=False)+"\n"+proc.stdout+proc.stderr+f"exit {proc.returncode}\n")
        proc.check_returncode()
        return proc.stdout.strip()

    registry=out/"registry"
    source=src/"data/competition-rules.jsonl"
    config=src/"config.terra.json"
    commands=("registry.py","--root",registry)
    def reg(*args,result=None):
        ret=json.loads(invoke(*commands,*args))
        if result:
            write(out/result,ret)
        return ret

    receipt=reg("import","--rules",source,result="import.json")
    status=reg("status",result="import-status.json")
    assert not receipt["issues"] and receipt["imported"]==status["rule_count"]==62
    assert {x for x in status["rules"] if x.startswith("B001")}=={"B001@3.0","B001@3.1"}
    record(1,"registry import / status","导入规则包","60 进阶 ID 与 B001 两版本","分列 60 进阶和 2 基础版本","import-status.json")
    reg("import","--rules",source,result="repeat-import.json")
    assert reg("status")["rules"]==status["rules"]
    record(2,"registry import / status","重复导入","版本集合及数量一致","62 个版本，无重复","repeat-import.json")
    entries=source.read_text().splitlines()
    bad=out/"mixed-rules.jsonl"
    bad.write_text(entries[0]+"\n{bad row\n"+entries[-1]+"\n")
    receipt=reg("import","--rules",bad,result="mixed-import.json")
    assert receipt["imported"]==2 and [e["line"] for e in receipt["issues"]]==[2]
    record(3,"registry import","导入两条有效与一条坏行","有效行可用，坏行有行号","2 条有效，第 2 行报错","mixed-import.json")

    single=reg("build","--rule","R050@3.0","--config",config,result="single-build.json")
    before=reg("status",result="single-status.json")
    job_id=before["latest_build"]["R050@3.0"]
    single_output=registry/"builds"/job_id
    built_version=Auditor(single_output,None).version
    assert single["built"]==1 and before["jobs"][0]["artifact_version"]==built_version
    record(4,"registry build --rule","单条建设 R050","任务可查且产物可加载","加载 R050 产物并核对任务 ID 与引擎摘要","single-status.json")

    partial=out/"interruption.json"
    pause_script="""import json, pathlib, sys, time
src, marker=sys.argv[1:3]; sys.path.insert(0,src); sys.argv=[str(pathlib.Path(src)/'registry.py'),*sys.argv[3:]]
import app, registry
real=app.build
count=0
def pause_second(args):
    global count
    count+=1
    if count==2:
        pathlib.Path(marker).write_text(json.dumps({'next_out':str(args.out),'stopped_before_second_build':True}))
        while True:
            time.sleep(1)
    real(args)
app.build=pause_second
registry.main()
"""
    cmd=[sys.executable,"-I","-B","-c",pause_script,str(src),str(partial),
         "--root",str(registry),"build","--config",str(config)]
    with (out/"interrupted-process.log").open("w") as output:
        process=subprocess.Popen(cmd,env=env,text=True,stdout=output,stderr=subprocess.STDOUT)
        try:
            wait(partial.is_file)
        finally:
            stop(process)
    assert process.returncode==-15
    interrupted=reg("status",result="interrupted-status.json")
    waiting,=[j for j in interrupted["jobs"] if j["status"]=="running"]
    completed={j["id"]:j["sha256"] for j in interrupted["jobs"] if j["status"]=="built"}
    assert len(completed)==2 and job_id in completed
    resumed=reg("build","--config",config,result="resume-build.json")
    all_status=reg("status",result="batch-status.json")
    by_id={j["id"]:j for j in all_status["jobs"]}
    assert resumed=={"built":60,"reused":2,"failed":0}
    assert all_status["rule_count"]==len(by_id)==len(all_status["latest_build"])==62
    assert all(j["status"]=="built" and path_digest(registry/"builds"/j["id"])==j["sha256"] for j in by_id.values())
    assert by_id[waiting["id"]]["attempts"]==2
    assert all(by_id[j]["sha256"]==h for j,h in completed.items())
    write(out/"resume-verification.json",dict(interrupted_id=waiting["id"],attempts=2,
          preserved_completed=completed,kill_returncode=process.returncode,results=resumed))
    record(5,"registry status","批量建设后逐项查产物","建设状态覆盖全部规则并可核对摘要",
           "62 项均 built，逐项与磁盘 SHA-256 相符","batch-status.json")
    record(11,"registry build","第二个新任务登记后发 SIGTERM，再恢复","沿同 ID 续建，保留完成项",
           "终止前 2 项完成、1 项 running；恢复沿原 ID 执行第 2 次，已完成 2 项哈希一致",
           "resume-verification.json")

    failure_root=out/"failure-registry"
    fcmd=("registry.py","--root",failure_root)
    invoke(*fcmd,"import","--rules",bad)
    invoke(*fcmd,"build","--config",config)
    failure_status=json.loads(invoke(*fcmd,"status"))
    broken_key=failure_status["rules"][-1]
    broken_id=failure_status["latest_build"][broken_key]
    path=failure_root/"builds"/broken_id/"engine/policy.json"
    path.write_text(path.read_text()+" ")
    failure=json.loads(invoke(*fcmd,"build","--rule",broken_key,"--config",config))
    errors=json.loads(invoke(*fcmd,"errors"))
    assert failure["failed"]==1 and len(errors["jobs"])==len(errors["imports"])==1
    assert errors["jobs"][0]["id"]==broken_id and errors["imports"][0]["issues"][0]["line"]==2
    write(out/"errors.json",errors)
    record(6,"registry errors","在隔离副本损坏单条产物后筛选","只列失败 job 与有错导入",
           "只返回 1 个 build_failed 和第 2 行导入错误","errors.json")

    clicks=load(work/"browser/checks.json")
    assert len(clicks)==10 and all(c["exact_source_pixels"] for c in clicks)
    assert len({c["material"] for c in clicks if c["audit_unit_id"].startswith("u17f44a82")})==2
    rule_policy=load(build/"engine/policy.json")["rules"]
    assert len({c["rule"] for c in clicks})==6
    assert all(c["rule_text"]==rule_policy[c["rule"].replace(" · ","@")]["rule_text"] for c in clicks)
    record(7,"证据页 → 运行审核 → 点击证据","点击 R005 两页、R060、R035、双面重量",
           "对应源页与框内内容一致","10 次点击均与导出框和源页一致，其中 1 次为整页引用","../browser/checks.json","Firefox 浏览器实操")
    record(8,"证据页 → 规则原文","展开 R005、R060、R035 和 R041 的原文",
           "显示任务指定版本和实际加载文本","6 个规则版本与构建产物逐字相同","../browser/checks.json","Firefox 浏览器实操")

    feedback=work/"feedback"
    repair=feedback/"repair"
    for state,artifact in (("baseline",feedback/"baseline"),("candidate",feedback/"candidate")):
        check=out/f"compare-{state}"
        check.mkdir()
        shutil.copyfile(repair/f"{state}.jsonl",check/"predictions.jsonl")
        invoke("evaluate_run.py","--run",check,"--artifacts",artifact,"--input",repair/"inputs.jsonl",
               "--references",repair/"references.jsonl","--skip-annotations")
    invoke("compare_runs.py","--baseline",out/"compare-baseline/evaluation.json","--candidate",
           out/"compare-candidate/evaluation.json","--out",out/"comparison.json")
    assert load(out/"comparison.json")["R042@3.0"]["fixed"]==["fixture-042-day-30"]
    record(9,"compare_runs.py","比较临时缺陷基线和反馈候选","同规则和单位，定位修复",
           "R042 第 30 天由错转对","comparison.json")

    repeat=reg("build","--config",config,result="repeat-build.json")
    assert repeat=={"built":0,"reused":62,"failed":0}
    assert reg("status")["jobs"]==all_status["jobs"]
    retried=json.loads(invoke(*fcmd,"retry","--rule",broken_key,"--config",config))
    retried_again=json.loads(invoke(*fcmd,"retry","--rule",broken_key,"--config",config))
    final_status=json.loads(invoke(*fcmd,"status"))
    repaired=next(job for job in final_status["jobs"] if job["id"]==broken_id)
    assert retried=={"built":1,"reused":0,"failed":0} and retried_again=={"built":0,"reused":1,"failed":0}
    assert repaired["status"]=="built" and repaired["failed_attempts"][0]["code"]=="build_failed"
    assert (failure_root/repaired["recoverable_previous_artifact"]).exists()
    write(out/"retry-verification.json",dict(repeated_batch=repeat,repaired=repaired,retry=retried,repeat=retried_again))
    record(10,"registry build / retry","重跑全批并显式重试一个失败任务","0 个重复任务，旧错误可回查",
           "全批复用 62 项；同 ID 修复 1 次、再次复用，保留错误与坏产物","retry-verification.json")

    export=out/"export"
    export.mkdir()
    reg("export","--out",export/"ledger.csv")
    with (export/"ledger.csv").open() as stream:
        ledger=list(csv.DictReader(stream))
    assert len(ledger)==60 and all(r["build_status"]=="built" for r in ledger)
    for row in ledger:
        path,job_id=row["trace_path"].split("#")
        assert (export/path).resolve()==(registry/"state.json").resolve()
        job=by_id[job_id]
        assert job["artifact_version"]==row["artifact_version"]
    demo=work/"demo"
    family=work/"boundary"
    exports={"predictions.jsonl":demo/"predictions.jsonl",
             "predictions.jsonl.trace.jsonl":demo/"predictions.jsonl.trace.jsonl",
             "annotations.jsonl":demo/"annotations.jsonl","evaluation.json":demo/"conclusion.json"}
    for name,original in exports.items():
        shutil.copyfile(original,export/name)
        assert sha(original)==sha(export/name)
    pred_ids={r["audit_unit_id"] for line in (demo/"predictions.jsonl").read_text().splitlines() if (r:=json.loads(line))}
    assert len(pred_ids)==load(demo/"conclusion.json")["metrics"]["all"]==18
    record(12,"registry export + infer / evaluate 输出","导出建设台账、预测、迹线、评分","可按 ID 查产物和输出",
           "60 条台账逐项匹配任务，三类导出均核对 SHA-256","export/ledger.csv")

    rehearsal=load(feedback/"rehearsal.json")
    records={r["action"]:r for r in rehearsal["records"]}
    assert records["activated"]["loaded_engine"]!=records["baseline"]["loaded_engine"]
    assert records["activated"]["label"]=="pass" and records["rolled_back"]["label"]=="reject"
    assert records["rolled_back"]["loaded_engine"]==records["baseline"]["loaded_engine"]
    stable=("build_hash","loaded_engine","runtime_hash","label")
    assert all(records["negative_candidate_refused"][field]==records["baseline"][field] for field in stable)
    record(13,"releases activate","加载通过门槛的反馈候选，并尝试激活负对照","只允许通过门槛的候选",
           "激活后独立进程加载候选引擎；多 1 个保护错误的候选被拒","../feedback/rehearsal.json")
    record(14,"releases rollback","回滚后新进程加载","实际引擎哈希与临时基线相同",
           "基线构建、引擎和运行时哈希逐项匹配","../feedback/rehearsal.json")

    plugins=out/"plugins.json"
    write(plugins,dict(conclusion=True,evidence=False))
    def evaluate_plugins(name):
        invoke("evaluation_plugins.py","--plugin","all","--config",plugins,
               "--inputs",family/"inputs/tasks.jsonl","--outputs",family/"predictions.jsonl",
               "--references",family/"references.jsonl","--out",out/name)
        result=load(out/name)
        assert result["evidence"]["disabled"] and result["evidence"]["call_count"]==0
        assert result["conclusion"]["call_count"]==1 and result["conclusion"]["metrics"]["accuracy"]==1
        return result
    first_plugins=evaluate_plugins("plugins-report.json")
    record(15,"evaluation_plugins.py --config","禁用证据插件，保持结论插件","禁用插件 0 次",
           "evidence 0 次，conclusion 1 次并返回正确率","plugins-report.json")

    pointer=feedback/"release-state.json"
    releases=("releases.py","--state",pointer,"current")
    def snapshot():
        registry_status=reg("status")
        return {"rules":registry_status["rules"],"job_ids":sorted(j["id"] for j in registry_status["jobs"]),
            "latest":registry_status["latest_build"],"active":invoke(*releases),"pointer_hash":sha(pointer),
            "plugins":load(plugins),"plugin_config_hash":sha(plugins)}
    def product_boot(i):
        p=port()
        run=work/"demo"
        cmd=[sys.executable,"-B",str(src/"app.py"),"serve","--recorded","--run",str(run),
             "--artifacts",str(build),"--input",str(root/"demo/inputs/tasks.jsonl"),"--port",str(p)]
        with (out/f"restart-{i}-server.log").open("w") as output:
            proc=subprocess.Popen(cmd,env=env,text=True,stdout=output,stderr=subprocess.STDOUT)
            try:
                with wait(lambda:connect(p)):
                    pass
                url=f"http://127.0.0.1:{p}"
                with urlopen(url+"/api/tasks",timeout=4) as response:
                    catalog=json.load(response)
                uid=catalog["tasks"][0]["audit_unit_id"]
                req=Request(url+"/api/audit",data=json.dumps({"audit_unit_id":uid}).encode(),
                            headers={"Content-Type":"application/json"})
                with urlopen(req,timeout=4) as response:
                    audit=json.load(response)
                return proc.pid,{"ids":[t["audit_unit_id"] for t in catalog["tasks"]],
                    "rules":catalog["rules"],"engine":audit["prediction"]["artifact_version"],
                    "trace":audit["prediction"]["trace_id"],"calls":audit["call_count"]}
            finally:
                stop(proc)
    before_state=snapshot()
    pid1,first=product_boot(1)
    pid2,second=product_boot(2)
    after_state=snapshot()
    assert pid1!=pid2 and first==second and first["calls"]==0 and before_state==after_state
    assert evaluate_plugins("plugins-after-restart.json")==first_plugins
    write(out/"restart-verification.json",dict(pids=[pid1,pid2],product=second,stable_state=after_state))
    record(16,"app.py serve --recorded + 管理 CLI","两次起停产品，重新检查规则、任务、发布指针、插件",
           "持久对象 ID 和配置相同","不同 PID 返回同任务 ID、轨迹及引擎；规则、建设 ID、版本和插件哈希一致",
           "restart-verification.json","本机产品重启 / CLI 实操")

    with (out/"product-operations.csv").open("w",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=list(operations[1]))
        writer.writeheader()
        writer.writerows(operations[i] for i in range(1,17))
    print("16 product operations passed in the local rehearsal")


if __name__=="__main__":
    main()
