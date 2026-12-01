"""Build and resolve the 60-rule release ledger from actual build jobs and inference traces."""
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from protocol.contracts import read_rows
from vision import read_json, write_rows


def rows_csv(path):
    with path.open(encoding="utf-8",newline="") as stream:
        return list(csv.DictReader(stream))


def create(work, package=ROOT):
    registry=read_json(work/"product/registry/state.json")
    exported=rows_csv(work/"product/export/ledger.csv")
    traces=defaultdict(list)
    for trace in read_rows(work/"matrix/predictions.jsonl.trace.jsonl",False):
        traces[f'{trace["rule_id"]}@{trace["rule_version"]}'].append(trace)
    evidence=work/"release-ledger"
    evidence.mkdir()
    state=evidence/"build-jobs.jsonl"
    write_rows(state,(registry["jobs"][job] for _,job in sorted(registry["latest_build"].items())))
    source=package/"coverage/rule-definition-diff.json"
    definition_diff=read_json(source)
    source_sha=hashlib.sha256((package/"src/data/competition-rules.jsonl").read_bytes()).hexdigest()
    assert definition_diff["rule_source_sha256_after"]==source_sha
    history=read_json(package/"coverage/historical-metrics.json")["groups"]
    ledger=[]
    for row in exported:
        key=f'{row["rule_id"]}@{row["rule_version"]}'
        job_id=registry["latest_build"][key]
        job=registry["jobs"][job_id]
        cases=traces[key]
        assert cases and all(c["execution_status"]=="completed" for c in cases)
        assert job["status"]=="built" and row["artifact_version"]==job["artifact_version"]
        hist=history.get(key,[])
        datasets=" | ".join(f'{m["dataset"]}, {key}, n={m["all"]}' for m in hist)
        def metric(field):
            return " | ".join(f'{m["dataset"]}={m[field]:.4f}' for m in hist) if hist else "N/A"
        ledger.append({
            "rule_id":row["rule_id"],"rule_version":row["rule_version"],"build_status":job["status"],
            "build_job_id":job_id,"single_build_sha256":job["sha256"],"artifact_version":job["artifact_version"],
            "artifact_sha256":row["artifact_sha256"],"build_record_path":"build-jobs.jsonl#"+job_id,
            "trace_path":"../matrix/predictions.jsonl.trace.jsonl#"+cases[0]["trace_id"],
            "inference_artifact_version":cases[0]["artifact_version"],"inference_completed":len(cases),
            "shared_capabilities":row["shared_capabilities"],"build_seconds":row["build_seconds"],
            "manual_edit_count":int(definition_diff["entries"][key]["rule_definition_changed"]),
            "manual_edit_count_scope":"RC1 到 RC2 规则定义行变动数；历史人工编辑次数未知",
            "manual_edit_diff":"../../coverage/rule-definition-diff.json#"+key,
            "accuracy":metric("accuracy"),"machine_review_rate":metric("machine_review_rate"),
            "metric_scope":datasets or "本规则无已核实的真实评测；现有记录是离线或接口测试。",
            "metric_evidence":"../../coverage/historical-metrics.json#"+key if hist else "N/A",
        })
    assert [row["rule_id"] for row in ledger]==[f"R{i:03d}" for i in range(1,61)]
    write_csv(evidence/"60条建设台账.csv",ledger)
    return evidence


def write_csv(path, rows):
    with path.open("w",encoding="utf-8",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def inspect(path,rule=None):
    root=path.parent
    files={}
    counts={"build":0,"trace":0,"diff":0,"metrics":0}
    def record(link,fmt):
        relative,marker=link.split("#",1)
        file=(root/relative).resolve()
        if file not in files:
            if fmt in ("id","trace_id"):
                files[file]={row[fmt]:row for row in read_rows(file,False)}
            else:
                section="entries" if fmt=="diff" else "groups"
                files[file]=read_json(file)[section]
        return files[file][marker]
    rows=rows_csv(path)
    assert [r["rule_id"] for r in rows]==[f"R{i:03d}" for i in range(1,61)]
    assert len({r["build_job_id"] for r in rows})==60
    result=None
    for row in rows:
        key=row["rule_id"]+"@"+row["rule_version"]
        a=record(row["build_record_path"],"id")
        b=record(row["trace_path"],"trace_id")
        diff=record(row["manual_edit_diff"],"diff")
        assert a["rule"]==key and a["status"]=="built" and a["sha256"]==row["single_build_sha256"]
        assert a["artifact_version"]==row["artifact_version"]
        assert b["rule_id"]==row["rule_id"] and b["rule_version"]==row["rule_version"]
        assert b["artifact_version"]==row["inference_artifact_version"]
        assert int(row["manual_edit_count"])==int(diff["rule_definition_changed"])
        counts["build"]+=1
        counts["trace"]+=1
        counts["diff"]+=1
        metrics=record(row["metric_evidence"],"metrics") if row["metric_evidence"]!="N/A" else []
        if metrics:
            assert all(m["all"]>0 and m["rule_version"]==row["rule_version"] for m in metrics)
            counts["metrics"]+=1
        else:
            assert row["accuracy"]==row["machine_review_rate"]=="N/A"
        if rule==row["rule_id"]:
            result={"ledger":row,"build_job":a,"trace":b,"rule_diff":diff,"historical_scores":metrics}
    return result if rule else counts


if __name__=="__main__":
    import argparse
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("rule",nargs="?",help="Example R042; omit to verify every row and link")
    cli.add_argument("--path",type=Path,default=ROOT/"evidence/release-ledger/60条建设台账.csv")
    args=cli.parse_args()
    value=inspect(args.path,args.rule)
    if value is None:
        cli.error("Use an advanced rule ID R001–R060")
    print(json.dumps(value,ensure_ascii=False,indent=2))
